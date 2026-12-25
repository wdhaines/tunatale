/**
 * Tests for DrillCard shared flashcard component.
 */
import { describe, it, expect, vi } from "vitest";
import { render, fireEvent } from "@testing-library/svelte";
import DrillCard from "./DrillCard.svelte";
import fixture from "#lib/sentence-card/anki-render.fixture.json";
import { makeSRSItemDetail } from "../../test/factories";

describe("DrillCard", () => {
  describe("recognition direction", () => {
    const item = makeSRSItemDetail({
      text: "dober dan",
      translation: "good day",
      audio_url: "/api/media/sl_dober_dan.mp3",
      image_url: "/api/media/dober_dan.jpg",
      grammar: "phrase, masc",
      note: "common greeting",
    });

    it("front renders audio element with autoplay and Slovene text", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      const audio = container.querySelector("audio");
      expect(audio).toBeTruthy();
      expect(audio?.getAttribute("autoplay")).toBe("");
      expect(audio?.getAttribute("src")).toBe("/api/media/sl_dober_dan.mp3");
      expect(container.textContent).toContain("dober dan");
    });

    it("front shows play button for manual replay", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { getByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      expect(getByRole("button", { name: "Play audio" })).toBeTruthy();
    });

    it("front does NOT show image, English, grammar, note before reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      expect(container.textContent).not.toContain("good day");
      expect(container.textContent).not.toContain("common greeting");
      expect(container.querySelector("img")).toBeNull();
    });

    it("back stacks: Slovene still in DOM, <hr>, image, English, grammar, note", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));

      // Slovene still visible
      expect(container.textContent).toContain("dober dan");
      // HR divider exists
      expect(container.querySelector("hr")).toBeTruthy();
      // Image shown
      expect(container.querySelector("img")).toBeTruthy();
      // English translation
      expect(container.textContent).toContain("good day");
      // Grammar shown
      expect(container.textContent).toContain("phrase, masc");
      // Note shown
      expect(container.textContent).toContain("common greeting");
    });

    it("back hides empty grammar/note divs", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const noGramNote = makeSRSItemDetail({
        text: "hvala",
        translation: "thank you",
        grammar: "",
        note: "",
      });
      const { findByRole, container } = render(DrillCard, {
        item: noGramNote,
        direction: "recognition",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.querySelector(".gram")).toBeNull();
      expect(container.querySelector(".note")).toBeNull();
    });

    it("shows all four rating buttons after reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, getByText } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(getByText("Again")).toBeTruthy();
      expect(getByText("Hard")).toBeTruthy();
      expect(getByText("Good")).toBeTruthy();
      expect(getByText("Easy")).toBeTruthy();
    });
  });

  describe("production direction", () => {
    const item = makeSRSItemDetail({
      text: "dober dan",
      translation: "good day",
      audio_url: "/api/media/sl_dober_dan.mp3",
      image_url: "/api/media/dober-dan.jpg",
      grammar: "phrase",
      note: "greeting",
    });

    it("front: image only (no text)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { queryByText, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      expect(container.querySelector("img")).toBeTruthy();
      expect(queryByText("dober dan")).toBeFalsy();
      expect(queryByText("good day")).toBeFalsy();
    });

    it("back: image stays on top after reveal, <hr>, then audio + Slovene + English + grammar + note", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container, findByText } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));

      // Wait for back content to render
      await findByText("dober dan"); // Slovene text indicates back is shown

      // Image still visible AFTER reveal
      const img = container.querySelector("img");
      expect(img).toBeTruthy();
      expect(img?.getAttribute("src")).toBe("/api/media/dober-dan.jpg");

      // HR divider between front and back
      expect(container.querySelector("hr")).toBeTruthy();

      // Audio element on back
      const audios = container.querySelectorAll("audio");
      expect(audios.length).toBe(1);

      // Slovene and English visible
      expect(container.textContent).toContain("dober dan");
      expect(container.textContent).toContain("good day");

      // Grammar and note
      expect(container.textContent).toContain("phrase");
      expect(container.textContent).toContain("greeting");
    });

    it("front renders image only (no audio), falls back to translation when no image", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { container } = render(DrillCard, { item, direction: "production", onRate });
      expect(container.querySelector("audio")).toBeNull();
      expect(container.querySelector("img")).toBeTruthy();
    });

    it("front falls back to translation text when image_url is null", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const noImg = makeSRSItemDetail({ text: "hvala", translation: "thank you", image_url: null });
      const { findByText } = render(DrillCard, { item: noImg, direction: "production", onRate });
      expect(await findByText("thank you")).toBeTruthy();
    });
  });

  describe("cloze card", () => {
    const clozeItem = makeSRSItemDetail({
      text: "vsak",
      translation: "every",
      card_type: "cloze",
      source_sentence: "Odprto je vsak dan",
      source_sentence_translation: "It is open every day",
      audio_url: "/api/media/sl_vsak.mp3",
      grammar: "adj",
      note: "common word",
    });

    it("front shows sentence with blank, no leak of answer word", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { container } = render(DrillCard, { item: clozeItem, direction: "production", onRate });
      expect(container.textContent).toContain("[...]");
      expect(container.textContent).toContain("Odprto je");
      expect(container.textContent).toContain("dan");
      expect(container.textContent).not.toContain("vsak");
    });

    it("reveal shows filled sentence with answer highlighted", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container } = render(DrillCard, {
        item: clozeItem,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.innerHTML).toContain('<mark class="cloze-answer">');
      expect(container.textContent).toContain("vsak");
      expect(container.textContent).toContain("every");
    });

    it("reveal shows audio, sentence translation, word translation, grammar, note", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container } = render(DrillCard, {
        item: clozeItem,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.querySelector("audio")).toBeTruthy();
      expect(container.textContent).toContain("It is open every day");
      expect(container.textContent).toContain("every");
      expect(container.textContent).toContain("adj");
      expect(container.textContent).toContain("common word");
    });

    it("front falls back to translation when cloze but no source_sentence or image", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const noSentence = makeSRSItemDetail({
        text: "vsak",
        translation: "every",
        card_type: "cloze",
        source_sentence: "",
        image_url: null,
      });
      const { findByText } = render(DrillCard, {
        item: noSentence,
        direction: "production",
        onRate,
      });
      expect(await findByText("every")).toBeTruthy();
    });

    it("reveal shows word audio button when word_audio_url is present", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "vsak",
        translation: "every",
        card_type: "cloze",
        source_sentence: "Odprto je vsak dan",
        source_sentence_translation: "It is open every day",
        audio_url: "/api/media/sentence.mp3",
        word_audio_url: "/api/media/tts_vsak.mp3",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      const audios = container.querySelectorAll("audio");
      expect(audios.length).toBe(2);
      const wordBtn = container.querySelector('button[aria-label="Play word audio"]');
      expect(wordBtn).toBeTruthy();
      expect(container.textContent).toContain("vsak");
    });

    it("reveal renders gracefully without word_audio_url", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "še",
        translation: "still",
        card_type: "cloze",
        source_sentence: "Ja, še nisem videl.",
        source_sentence_translation: "Yes, I haven't seen yet.",
        audio_url: "/api/media/sentence.mp3",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      const audios = container.querySelectorAll("audio");
      expect(audios.length).toBe(1);
      const wordBtn = container.querySelector('button[aria-label="Play word audio"]');
      expect(wordBtn).toBeNull();
    });

    it("masks non-ASCII Slovene word (še) with Unicode-aware word boundary", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "še",
        translation: "still",
        card_type: "cloze",
        source_sentence: "Ja, še nisem videl.",
        source_sentence_translation: "Yes, I haven't seen yet.",
      });
      const { container } = render(DrillCard, { item, direction: "production", onRate });
      expect(container.textContent).toContain("[...]");
      expect(container.textContent).toContain("Ja,");
      expect(container.textContent).toContain("nisem videl.");
      expect(container.textContent).not.toContain("še");
    });

    it("renders {{c1::surface::hint}} as [...] in blank", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "Ljubljano",
        translation: "Ljubljana",
        card_type: "cloze",
        source_sentence: "Grem v {{c1::Ljubljano::ljubljana, acc sg}} s prijateljem.",
        source_sentence_translation: "I'm going to Ljubljana with a friend.",
      });
      const { container } = render(DrillCard, { item, direction: "production", onRate });
      expect(container.textContent).toContain("[...]");
      expect(container.textContent).toContain("Grem v");
      expect(container.textContent).toContain("s prijateljem.");
      expect(container.textContent).not.toContain("Ljubljano");
      expect(container.textContent).not.toContain("ljubljana, acc sg");
    });

    it("renders surface from {{c1::surface::hint}} in answer", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "Ljubljano",
        translation: "Ljubljana",
        card_type: "cloze",
        source_sentence: "Grem v {{c1::Ljubljano::ljubljana, acc sg}} s prijateljem.",
        source_sentence_translation: "I'm going to Ljubljana with a friend.",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.innerHTML).toContain('<mark class="cloze-answer">Ljubljano</mark>');
      expect(container.textContent).toContain("Ljubljano");
    });

    it("renders plain {{c1::surface}} as [...] in blank", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "ki",
        translation: "that/which",
        card_type: "cloze",
        source_sentence: "Knjiga, {{c1::ki}} je tam.",
        source_sentence_translation: "The book that is there.",
      });
      const { container } = render(DrillCard, { item, direction: "production", onRate });
      expect(container.textContent).toContain("[...]");
      expect(container.textContent).toContain("Knjiga,");
      expect(container.textContent).toContain("je tam.");
      expect(container.textContent).not.toContain("ki");
    });

    it("renders plain {{c1::surface}} answer with highlighted word", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "ki",
        translation: "that/which",
        card_type: "cloze",
        source_sentence: "Knjiga, {{c1::ki}} je tam.",
        source_sentence_translation: "The book that is there.",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.innerHTML).toContain('<mark class="cloze-answer">ki</mark>');
      expect(container.textContent).toContain("ki");
    });

    it("blanks every occurrence of a repeated hinted cloze in the prompt", async () => {
      // make_morphology_cloze_text wraps *every* occurrence of the surface, so a
      // surface that repeats in one sentence yields two {{c1::...}} spans. The
      // prompt must blank both — not leave the second as raw markup.
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "sem",
        translation: "to be (1sg)",
        card_type: "cloze",
        source_sentence: "Jaz {{c1::sem::biti, 1sg}} tu in {{c1::sem::biti, 1sg}} tam.",
        source_sentence_translation: "I am here and am there.",
      });
      const { container } = render(DrillCard, { item, direction: "production", onRate });
      expect(container.textContent).not.toContain("{{c1::");
      expect(container.textContent).not.toContain("sem");
      expect(container.textContent).not.toContain("biti, 1sg");
      const blanks = (container.textContent?.match(/\[\.\.\.\]/g) || []).length;
      expect(blanks).toBe(2);
    });

    it("highlights every occurrence of a repeated hinted cloze in the answer", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "sem",
        translation: "to be (1sg)",
        card_type: "cloze",
        source_sentence: "Jaz {{c1::sem::biti, 1sg}} tu in {{c1::sem::biti, 1sg}} tam.",
        source_sentence_translation: "I am here and am there.",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.innerHTML).not.toContain("{{c1::");
      const marks = (container.innerHTML.match(/<mark class="cloze-answer">sem<\/mark>/g) || [])
        .length;
      expect(marks).toBe(2);
    });

    it("shows grammar hint on the answer side", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "sem",
        translation: "to be (1sg)",
        card_type: "cloze",
        source_sentence: "Jaz {{c1::sem::biti, 1sg}} tu in {{c1::sem::biti, 1sg}} tam.",
        source_sentence_translation: "I am here and am there.",
        grammar: "biti, 1st person singular",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      expect(container.textContent).not.toContain("biti, 1st person singular");
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.textContent).toContain("biti, 1st person singular");
    });
  });

  describe("rating callbacks", () => {
    it('calls onRate("good") when Good clicked', async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.click(await findByRole("button", { name: "Good" }));
      expect(onRate).toHaveBeenCalledWith("good", expect.any(Number));
    });

    it('calls onRate("again") when Again clicked', async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.click(await findByRole("button", { name: "Again" }));
      expect(onRate).toHaveBeenCalledWith("again", expect.any(Number));
    });

    it('calls onRate("hard") when Hard clicked', async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.click(await findByRole("button", { name: "Hard" }));
      expect(onRate).toHaveBeenCalledWith("hard", expect.any(Number));
    });

    it('calls onRate("easy") when Easy clicked', async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.click(await findByRole("button", { name: "Easy" }));
      expect(onRate).toHaveBeenCalledWith("easy", expect.any(Number));
    });
  });

  describe("audio play button", () => {
    it("calls audioEl.play() when play button clicked", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        audio_url: "/api/media/test.mp3",
      });
      const { getByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      const audio = container.querySelector("audio");
      expect(audio).toBeTruthy();
      const playMock = vi.fn().mockResolvedValue(undefined);
      if (audio) {
        audio.play = playMock;
      }
      await fireEvent.click(getByRole("button", { name: "Play audio" }));
      expect(playMock).toHaveBeenCalled();
    });

    it("swallows rejected play() (autoplay-policy block) without surfacing", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({ audio_url: "/api/media/test.mp3" });
      const { getByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      const audio = container.querySelector("audio");
      const playMock = vi.fn().mockRejectedValue(new Error("blocked"));
      if (audio) audio.play = playMock;

      await fireEvent.click(getByRole("button", { name: "Play audio" }));
      // Catch handler must absorb the rejection. Yield to let microtasks drain.
      await new Promise<void>((resolve) => queueMicrotask(() => resolve()));
      expect(playMock).toHaveBeenCalled();
    });
  });

  describe("word audio play button", () => {
    const clozeItem = makeSRSItemDetail({
      text: "vsak",
      translation: "every",
      card_type: "cloze",
      source_sentence: "Odprto je vsak dan",
      source_sentence_translation: "It is open every day",
      audio_url: "/api/media/sentence.mp3",
      word_audio_url: "/api/media/tts_vsak.mp3",
    });

    it("calls wordAudioEl.play() when word-audio button clicked", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container, getByLabelText } = render(DrillCard, {
        item: clozeItem,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));

      const wordAudio = container.querySelector(
        'audio[src="/api/media/tts_vsak.mp3"]',
      ) as HTMLAudioElement | null;
      expect(wordAudio).toBeTruthy();
      const playMock = vi.fn().mockResolvedValue(undefined);
      if (wordAudio) wordAudio.play = playMock;

      await fireEvent.click(getByLabelText("Play word audio"));
      expect(playMock).toHaveBeenCalled();
    });

    it("swallows rejected word-audio play() (autoplay-policy block)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container, getByLabelText } = render(DrillCard, {
        item: clozeItem,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));

      const wordAudio = container.querySelector(
        'audio[src="/api/media/tts_vsak.mp3"]',
      ) as HTMLAudioElement | null;
      const playMock = vi.fn().mockRejectedValue(new Error("blocked"));
      if (wordAudio) wordAudio.play = playMock;

      await fireEvent.click(getByLabelText("Play word audio"));
      await new Promise<void>((resolve) => queueMicrotask(() => resolve()));
      expect(playMock).toHaveBeenCalled();
    });
  });

  describe("card with null audio_url", () => {
    it("renders cleanly without audio element or play button", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        audio_url: null,
      });
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      expect(container.querySelector("audio")).toBeNull();
      expect(container.querySelector('button[aria-label="Play audio"]')).toBeNull();
    });
  });

  describe("keyboard shortcuts", () => {
    it("Space reveals the card when not yet revealed", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole, queryByRole } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await findByRole("button", { name: "Show" });
      await fireEvent.keyDown(window, { key: " " });
      expect(await findByRole("button", { name: "Good" })).toBeTruthy();
      expect(queryByRole("button", { name: "Show" })).toBeNull();
    });

    it("Enter reveals the card when not yet revealed", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await findByRole("button", { name: "Show" });
      await fireEvent.keyDown(window, { key: "Enter" });
      expect(await findByRole("button", { name: "Good" })).toBeTruthy();
    });

    it("preventDefault is called for Space so the page does not scroll", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await findByRole("button", { name: "Show" });
      const event = new KeyboardEvent("keydown", { key: " ", bubbles: true, cancelable: true });
      window.dispatchEvent(event);
      expect(event.defaultPrevented).toBe(true);
    });

    it("ignores keydown when event.repeat is true (no reveal)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole, queryByRole } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await findByRole("button", { name: "Show" });
      await fireEvent.keyDown(window, { key: " ", repeat: true });
      expect(queryByRole("button", { name: "Show" })).toBeTruthy();
    });

    it("ignores keydown with metaKey/ctrlKey/altKey held", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await findByRole("button", { name: "Show" });
      await fireEvent.keyDown(window, { key: " ", metaKey: true });
      await fireEvent.keyDown(window, { key: " ", ctrlKey: true });
      await fireEvent.keyDown(window, { key: " ", altKey: true });
      expect(await findByRole("button", { name: "Show" })).toBeTruthy();
    });

    it("ignores keydown when target is an input element", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await findByRole("button", { name: "Show" });

      const input = document.createElement("input");
      container.appendChild(input);
      input.focus();
      await fireEvent.keyDown(input, { key: " " });

      expect(await findByRole("button", { name: "Show" })).toBeTruthy();
      input.remove();
    });

    it("ignores keydown when target is a textarea element", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await findByRole("button", { name: "Show" });

      const textarea = document.createElement("textarea");
      container.appendChild(textarea);
      textarea.focus();
      await fireEvent.keyDown(textarea, { key: " " });

      expect(await findByRole("button", { name: "Show" })).toBeTruthy();
      textarea.remove();
    });

    it("ignores keydown when target is a select element", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await findByRole("button", { name: "Show" });

      const select = document.createElement("select");
      container.appendChild(select);
      select.focus();
      await fireEvent.keyDown(select, { key: " " });

      expect(await findByRole("button", { name: "Show" })).toBeTruthy();
      select.remove();
    });

    it("ignores keydown when target is contenteditable", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await findByRole("button", { name: "Show" });

      const editable = document.createElement("div");
      editable.setAttribute("contenteditable", "true");
      editable.tabIndex = 0;
      container.appendChild(editable);
      editable.focus();
      await fireEvent.keyDown(editable, { key: " " });

      expect(await findByRole("button", { name: "Show" })).toBeTruthy();
      editable.remove();
    });

    it("ignores other keys when not revealed", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await findByRole("button", { name: "Show" });
      await fireEvent.keyDown(window, { key: "1" });
      expect(await findByRole("button", { name: "Show" })).toBeTruthy();
    });

    it("'1' grades again after reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: "1" });
      expect(onRate).toHaveBeenCalledWith("again", expect.any(Number));
    });

    it("'2' grades hard after reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: "2" });
      expect(onRate).toHaveBeenCalledWith("hard", expect.any(Number));
    });

    it("'3' grades good after reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: "3" });
      expect(onRate).toHaveBeenCalledWith("good", expect.any(Number));
    });

    it("'4' grades easy after reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: "4" });
      expect(onRate).toHaveBeenCalledWith("easy", expect.any(Number));
    });

    it("Space grades good after reveal (Anki convention)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: " " });
      expect(onRate).toHaveBeenCalledWith("good", expect.any(Number));
    });

    it("Enter grades good after reveal (Anki convention)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: "Enter" });
      expect(onRate).toHaveBeenCalledWith("good", expect.any(Number));
    });

    it("ignores unrelated keys after reveal (no grading)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: "5" });
      expect(onRate).not.toHaveBeenCalled();
    });

    it("ignores grade keys while a grade is in flight (keyboard path)", async () => {
      let resolveRate: () => void = () => {};
      const onRate = vi.fn(
        () =>
          new Promise<void>((resolve) => {
            resolveRate = resolve;
          }),
      );
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.keyDown(window, { key: "3" });
      await fireEvent.keyDown(window, { key: "1" });
      expect(onRate).toHaveBeenCalledTimes(1);
      resolveRate();
    });

    it("ignores a second button click while a grade is in flight", async () => {
      let resolveRate: () => void = () => {};
      const onRate = vi.fn(
        () =>
          new Promise<void>((resolve) => {
            resolveRate = resolve;
          }),
      );
      const item = makeSRSItemDetail({});
      const { findByRole } = render(DrillCard, { item, direction: "recognition", onRate });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      await fireEvent.click(await findByRole("button", { name: "Good" }));
      await fireEvent.click(await findByRole("button", { name: "Again" }));
      expect(onRate).toHaveBeenCalledTimes(1);
      resolveRate();
    });
  });

  describe("answer hierarchy on reveal", () => {
    it("shows a keyboard hint inside the card", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({});
      const { container, findByRole } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await findByRole("button", { name: "Show" });
      expect(container.textContent).toContain("Space to flip");
      expect(container.textContent).toContain("1–4 to grade");
    });

    it("de-emphasizes the prompt image once revealed (revealed class on prompt container)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "izgubiti",
        translation: "lose",
        image_url: "/api/media/izgubiti.jpg",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      const prompt = container.querySelector(".prompt");
      expect(prompt?.classList.contains("revealed")).toBe(false);

      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(prompt?.classList.contains("revealed")).toBe(true);
    });
  });

  describe("gender article + POS disambiguation", () => {
    it("recognition front prefixes the headword with the gender article", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({ text: "orden", article: "en", translation: "order" });
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      const mainText = container.querySelector(".main-text");
      expect(mainText?.textContent).toBe("en orden");
    });

    it("shows the part of speech when the surface is ambiguous", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({ text: "fange", pos: "noun", article: "" });
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      expect(container.querySelector(".main-text")?.textContent).toContain("fange");
      expect(container.querySelector(".main-text")?.textContent).toContain("(noun)");
    });

    it("omits the POS when not provided (unambiguous surface)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({ text: "bil", pos: "", article: "en" });
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      const text = container.querySelector(".main-text")?.textContent ?? "";
      expect(text).toBe("en bil");
      expect(text).not.toContain("(");
    });

    it("production back prefixes the article and shows POS on the answer headword", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "fange",
        article: "en",
        pos: "noun",
        card_type: "vocab",
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      const answer = container.querySelector(".answer-text.slovene");
      expect(answer?.textContent).toBe("en fange (noun)");
    });

    // bd tunatale-p7ak: two cards with one spelling are told apart on the
    // recognition front by the sentence each was met in — never by a sense key,
    // which is the card's own answer.
    it("shows the context sentence under the word on a recognition front", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "gang",
        translation: "time",
        pos: "",
        context_sentence: "Jeg kommer med en gang.",
      });
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      expect(container.querySelector(".main-text")?.textContent).toBe("gang");
      expect(container.querySelector(".prompt .context-sentence")?.textContent).toBe(
        "Jeg kommer med en gang.",
      );
    });

    it("shows no context line when the card has its spelling to itself", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({ text: "hus", context_sentence: "" });
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      expect(container.querySelector(".context-sentence")).toBeNull();
    });

    it("keeps the context sentence off a production front, where it holds the answer", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "gang",
        translation: "time",
        card_type: "vocab",
        context_sentence: "Jeg kommer med en gang.",
      });
      const { container } = render(DrillCard, { item, direction: "production", onRate });
      expect(container.querySelector(".prompt .context-sentence")).toBeNull();
    });

    it("renders a bare headword when neither article nor POS is set", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({ text: "hund", article: "", pos: "" });
      const { container } = render(DrillCard, { item, direction: "recognition", onRate });
      expect(container.querySelector(".main-text")?.textContent).toBe("hund");
    });
  });

  describe("rich back-of-card extras", () => {
    const withExtras = () =>
      makeSRSItemDetail({
        text: "være",
        translation: "to be",
        card_type: "vocab",
        image_url: null,
        extras: [
          { label: "IPA", html: "/ˈʋæːɾə/", tier: "summary" },
          { label: "Inflections", html: "<table><tr><td>er</td></tr></table>", tier: "details" },
          { label: "Dictionary entry", html: "<h2>være</h2>", tier: "deep" },
        ],
      });

    it("does not render extras before reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { container } = render(DrillCard, {
        item: withExtras(),
        direction: "recognition",
        onRate,
      });
      expect(container.querySelector(".extras-summary")).toBeNull();
      expect(container.querySelector(".extras-details")).toBeNull();
    });

    it("renders summary extras inline and tiered fields in a Details disclosure on reveal", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container } = render(DrillCard, {
        item: withExtras(),
        direction: "recognition",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));

      // Summary tier is always visible inline.
      const summary = container.querySelector(".extras-summary");
      expect(summary?.textContent).toContain("IPA");
      expect(summary?.textContent).toContain("/ˈʋæːɾə/");

      // details + deep tiers live in one collapsed <details> labelled "Details".
      const details = container.querySelector("details.extras-details");
      expect(details).toBeTruthy();
      expect(details?.querySelector("summary")?.textContent).toBe("Details");
      expect(container.innerHTML).toContain("<td>er</td>");

      // The dictionary entry is nested behind its own disclosure inside Details.
      const deep = container.querySelector("details.extra-deep");
      expect(deep?.querySelector("summary")?.textContent).toBe("Dictionary entry");
      expect(deep?.innerHTML).toContain("<h2>være</h2>");
    });

    it("renders extras on the production answer side too", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const { findByRole, container } = render(DrillCard, {
        item: withExtras(),
        direction: "production",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.querySelector(".extras-summary")?.textContent).toContain("/ˈʋæːɾə/");
      expect(container.querySelector("details.extra-deep")).toBeTruthy();
    });

    it("renders no Details disclosure when only summary extras exist", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "være",
        extras: [{ label: "IPA", html: "/ˈʋæːɾə/", tier: "summary" }],
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.querySelector(".extras-summary")).toBeTruthy();
      expect(container.querySelector("details.extras-details")).toBeNull();
    });

    it("renders Details with no summary section when only collapsed extras exist", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({
        text: "være",
        extras: [{ label: "Inflections", html: "<i>er</i>", tier: "details" }],
      });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.querySelector(".extras-summary")).toBeNull();
      expect(container.querySelector("details.extras-details")).toBeTruthy();
      expect(container.querySelector("details.extra-deep")).toBeNull();
    });

    describe("headword tier (the Cebuano Handbook spelling, tunatale-h0q3.2)", () => {
      const withSpelling = (overrides = {}) =>
        makeSRSItemDetail({
          text: "maayo",
          translation: "good",
          card_type: "vocab",
          image_url: null,
          extras: [
            { label: "Spelling", html: "màáyo", tier: "headword" },
            { label: "Meaning", html: "nice, good, well", tier: "summary" },
          ],
          ...overrides,
        });

      it("sits under the word on the recognition front, before reveal", async () => {
        const onRate = vi.fn().mockResolvedValue(undefined);
        const { container } = render(DrillCard, {
          item: withSpelling(),
          direction: "recognition",
          onRate,
        });
        const word = container.querySelector(".prompt .main-text");
        expect(word?.textContent).toBe("maayo");
        expect(word?.nextElementSibling?.classList.contains("headword-extra")).toBe(true);
        expect(word?.nextElementSibling?.textContent).toBe("màáyo");
        // The back's own tiers are still hidden.
        expect(container.textContent).not.toContain("nice, good, well");
      });

      it("shows once on the recognition back, and never inside the reference panel", async () => {
        const onRate = vi.fn().mockResolvedValue(undefined);
        const { findByRole, container } = render(DrillCard, {
          item: withSpelling(),
          direction: "recognition",
          onRate,
        });
        await fireEvent.click(await findByRole("button", { name: "Show" }));
        expect(container.querySelectorAll(".headword-extra")).toHaveLength(1);
        expect(container.querySelector(".extras")?.textContent).not.toContain("màáyo");
        expect(container.querySelector(".extras-summary")?.textContent).toContain(
          "nice, good, well",
        );
      });

      it("is hidden on the production front and sits under the word on its back", async () => {
        const onRate = vi.fn().mockResolvedValue(undefined);
        const { findByRole, container } = render(DrillCard, {
          item: withSpelling(),
          direction: "production",
          onRate,
        });
        expect(container.querySelector(".headword-extra")).toBeNull();
        await fireEvent.click(await findByRole("button", { name: "Show" }));
        const word = container.querySelector(".answer .answer-text.slovene");
        expect(word?.textContent).toBe("maayo");
        expect(word?.nextElementSibling?.textContent).toBe("màáyo");
        expect(container.querySelectorAll(".headword-extra")).toHaveLength(1);
      });

      it("is not shown on a cloze, whose word is the blank", async () => {
        const onRate = vi.fn().mockResolvedValue(undefined);
        const item = withSpelling({ card_type: "cloze", source_sentence: "{{c1::maayo}} ka" });
        const { findByRole, container } = render(DrillCard, {
          item,
          direction: "production",
          onRate,
        });
        await fireEvent.click(await findByRole("button", { name: "Show" }));
        expect(container.querySelector(".headword-extra")).toBeNull();
      });
    });

    describe("the Also line (tunatale-fau0.1, moved to the back by tunatale-dqsl)", () => {
      // The tiers exactly as the review route serves them (backend/tests/test_same_fronts.py).
      const card = (over: Partial<Parameters<typeof makeSRSItemDetail>[0]> = {}) =>
        makeSRSItemDetail({
          text: "sen",
          translation: "late",
          card_type: "vocab",
          image_url: null,
          extras: [{ label: "Also", html: "also: sein", tier: "answer" }],
          ...over,
        });

      it("is not on the recognition front, and is under the answer on its back", async () => {
        const { findByRole, container } = render(DrillCard, {
          item: card(),
          direction: "recognition",
          onRate: vi.fn(),
        });
        expect(container.textContent).not.toContain("also: sein");
        await fireEvent.click(await findByRole("button", { name: "Show" }));
        const answer = container.querySelector(".answer .answer-text.english");
        expect(answer?.nextElementSibling?.textContent).toBe("also: sein");
        expect(container.textContent?.split("also: sein")).toHaveLength(2);
      });

      it("is hidden on the production front, and under the word on its back", async () => {
        const { findByRole, container } = render(DrillCard, {
          item: card(),
          direction: "production",
          onRate: vi.fn().mockResolvedValue(undefined),
        });
        expect(container.textContent).not.toContain("also: sein");
        await fireEvent.click(await findByRole("button", { name: "Show" }));
        const word = container.querySelector(".answer .answer-text.slovene");
        expect(word?.nextElementSibling?.textContent).toBe("also: sein");
      });

      it("leaves the spelling on the front", () => {
        const { container } = render(DrillCard, {
          item: card({
            text: "di",
            extras: [
              { label: "Spelling", html: "dì", tier: "headword" },
              { label: "Also", html: "short form: dilì", tier: "answer" },
            ],
          }),
          direction: "recognition",
          onRate: vi.fn(),
        });
        const lines = [...container.querySelectorAll(".prompt .headword-extra")];
        expect(lines.map((e) => e.textContent)).toEqual(["dì"]);
      });

      it("stays on the front, once, where it tells two cards apart", async () => {
        const { findByRole, container } = render(DrillCard, {
          item: card({
            text: "ta",
            extras: [{ label: "Also", html: "short for kitá", tier: "headword" }],
          }),
          direction: "recognition",
          onRate: vi.fn(),
        });
        const word = container.querySelector(".prompt .main-text");
        expect(word?.nextElementSibling?.textContent).toBe("short for kitá");
        await fireEvent.click(await findByRole("button", { name: "Show" }));
        expect(container.textContent?.split("short for kitá")).toHaveLength(2);
      });
    });

    it("renders nothing extra when the item has no extras (undefined)", async () => {
      const onRate = vi.fn().mockResolvedValue(undefined);
      const item = makeSRSItemDetail({ text: "være" });
      const { findByRole, container } = render(DrillCard, {
        item,
        direction: "recognition",
        onRate,
      });
      await fireEvent.click(await findByRole("button", { name: "Show" }));
      expect(container.querySelector(".extras-summary")).toBeNull();
      expect(container.querySelector("details.extras-details")).toBeNull();
    });
  });
});

describe("DrillCard has no cloze-rewrite control (tunatale-keb0)", () => {
  // It moved to the Cards viewer — see ClozeSentenceModal.test.ts. Rewriting a
  // sentence is card maintenance, and a maintenance action sitting on the answer
  // side of a card mid-grade is one stray click from changing what the card asks.
  // A guard, not a leftover: the control was here and was deliberately removed.
  it("shows no rewrite button on a revealed cloze", async () => {
    const clozeItem = makeSRSItemDetail({
      id: 42,
      text: "han",
      card_type: "cloze",
      source_sentence: "{{c1::han}} kommer i morgen",
      source_sentence_translation: "he is coming tomorrow",
    });
    const { getByRole, queryByRole } = render(DrillCard, {
      item: clozeItem,
      direction: "production",
      onRate: vi.fn().mockResolvedValue(undefined),
    });
    await fireEvent.click(getByRole("button", { name: /show/i }));

    expect(queryByRole("button", { name: /try again/i })).toBeNull();
    expect(queryByRole("button", { name: /rewrit/i })).toBeNull();
    // The sentence itself is still shown — only the control went.
    expect(getByRole("button", { name: /^good$/i })).toBeTruthy();
  });

  describe("contrast card", () => {
    // tunatale-ve4p.6. A cloze over a small paradigm: the grid is served with
    // the card (it is not in source_sentence), one cell is the blank, and the
    // other cells are the model.
    const paradigm = {
      root: "uban",
      english: "accompany",
      cells: [
        { form: "mouban", english: "will go along", blank: false },
        { form: "miuban", english: "went along", blank: true },
      ],
    };
    const bare = makeSRSItemDetail({
      text: "miuban",
      translation: "went along",
      card_type: "cloze",
      source_sentence: "{{c1::miuban}}",
      grammar: "uban · accompany",
      paradigm,
    });
    const cells = (container: HTMLElement) =>
      [...container.querySelectorAll(".paradigm-grid > *")].map((cell) => cell.textContent!.trim());

    it("front shows the root, the model form and a blank for the form asked for", () => {
      const { container } = render(DrillCard, {
        item: bare,
        direction: "production",
        onRate: vi.fn(),
      });
      expect(
        container.querySelector(".paradigm-root")!.textContent!.replace(/\s+/g, " ").trim(),
      ).toBe("uban · accompany");
      expect(cells(container)).toEqual(["will go along", "mouban", "went along", "[...]"]);
      // The answer is nowhere on the front.
      expect(container.querySelector(".prompt")!.textContent).not.toContain("miuban");
    });

    it("front does not repeat the blank as a sentence when the card has no line", () => {
      const { container } = render(DrillCard, {
        item: bare,
        direction: "production",
        onRate: vi.fn(),
      });
      expect(container.querySelector(".prompt .main-text")).toBeNull();
    });

    it("a card with a lesson line shows the line under the grid, same blank", () => {
      const item = makeSRSItemDetail({
        ...bare,
        text: "mouban",
        source_sentence: "{{c1::Mouban}} ko ugma.",
        paradigm: {
          ...paradigm,
          cells: [
            { form: "mouban", english: "will go along", blank: true },
            { form: "miuban", english: "went along", blank: false },
          ],
        },
      });
      const { container } = render(DrillCard, { item, direction: "production", onRate: vi.fn() });
      expect(cells(container)).toEqual(["will go along", "[...]", "went along", "miuban"]);
      expect(container.querySelector(".prompt .main-text")!.textContent).toBe("[...] ko ugma.");
    });

    it("back fills the blank cell with the answer, marked", async () => {
      const { container, getByText } = render(DrillCard, {
        item: bare,
        direction: "production",
        onRate: vi.fn(),
      });
      await fireEvent.click(getByText("Show"));
      expect(cells(container)).toEqual(["will go along", "mouban", "went along", "miuban"]);
      expect(container.querySelector(".paradigm-grid mark.cloze-answer")!.textContent).toBe(
        "miuban",
      );
      // The model cell is not marked: only the form that was asked for.
      expect(container.querySelectorAll(".paradigm-grid mark")).toHaveLength(1);
    });

    it("back of a card with no line adds nothing the grid already says", async () => {
      const item = makeSRSItemDetail({ ...bare, word_audio_url: "/api/srs/media/tts_miuban.mp3" });
      const { container, getByText } = render(DrillCard, {
        item,
        direction: "production",
        onRate: vi.fn(),
      });
      await fireEvent.click(getByText("Show"));
      const answer = container.querySelector(".answer")!;
      // The answer is in the grid, marked, once: not a second time below it.
      expect(container.querySelectorAll("mark.cloze-answer")).toHaveLength(1);
      expect(answer.querySelector(".main-text")).toBeNull();
      expect(answer.querySelector(".answer-text")).toBeNull();
      expect(answer.querySelector(".gram")).toBeNull();
      // What is left is the form's own audio.
      expect(answer.querySelector(".word-audio-btn")!.textContent).toContain("miuban");
    });

    it("back of a card with a line shows the line answered and its English, and no more", async () => {
      const item = makeSRSItemDetail({
        ...bare,
        text: "mouban",
        translation: "will go along",
        source_sentence: "{{c1::Mouban}} ko ugma.",
        source_sentence_translation: "I will come along tomorrow.",
      });
      const { container, getByText } = render(DrillCard, {
        item,
        direction: "production",
        onRate: vi.fn(),
      });
      await fireEvent.click(getByText("Show"));
      const answer = container.querySelector(".answer")!;
      expect(answer.querySelector(".main-text")!.textContent).toBe("Mouban ko ugma.");
      expect([...answer.querySelectorAll(".answer-text")].map((line) => line.textContent)).toEqual([
        "I will come along tomorrow.",
      ]);
      expect(answer.querySelector(".gram")).toBeNull();
    });

    it.each([
      ["null", null],
      ["absent", undefined],
    ])("an ordinary cloze (paradigm %s) has no grid and keeps its sentence", (_name, value) => {
      const item = makeSRSItemDetail({
        text: "sa",
        translation: "to",
        card_type: "cloze",
        source_sentence: "Moadto ko {{c1::sa}} merkado.",
        paradigm: value,
      });
      const { container } = render(DrillCard, { item, direction: "production", onRate: vi.fn() });
      expect(container.querySelector(".paradigm")).toBeNull();
      expect(container.querySelector(".prompt .main-text")!.textContent).toBe(
        "Moadto ko [...] merkado.",
      );
    });
  });

  // tunatale-ve4p.9. A focus card asks for a whole sentence. Its front is the
  // English with the focus in bold, served as runs (the bold is not stored);
  // the back is the sentence with the verb and the focus in bold.
  describe("focus card", () => {
    const run = (text: string, bold = false) => ({ text, bold });
    const item = makeSRSItemDetail({
      text: "Giinom ko ang tubig.",
      translation: "I drank the water.",
      card_type: "cloze",
      source_sentence: "{{c1::Giinom ko ang tubig.}}",
      source_sentence_translation: "",
      grammar: "inom · drink",
      focus: {
        prompt: [run("I drank "), run("the water", true), run(".")],
        answer: [run("Giinom", true), run(" ko "), run("ang tubig", true), run(".")],
      },
    });
    const bold = (el: Element) => [...el.querySelectorAll("b")].map((b) => b.textContent);

    it("front is the English with the focus in bold, and no blank", () => {
      const { container } = render(DrillCard, { item, direction: "production", onRate: vi.fn() });
      const prompt = container.querySelector(".prompt")!;
      expect(prompt.querySelector(".focus-prompt")!.textContent).toBe("I drank the water.");
      expect(bold(prompt)).toEqual(["the water"]);
      expect(prompt.textContent).not.toContain("[...]");
      expect(prompt.textContent).not.toContain("Giinom");
    });

    it("back is the sentence with the verb and the focus in bold, and the root", async () => {
      const { container, getByText } = render(DrillCard, {
        item,
        direction: "production",
        onRate: vi.fn(),
      });
      await fireEvent.click(getByText("Show"));
      const answer = container.querySelector(".answer")!;
      expect(answer.querySelector(".focus-answer")!.textContent).toBe("Giinom ko ang tubig.");
      expect(bold(answer)).toEqual(["Giinom", "ang tubig"]);
      // The English is on the front already; the sentence is not shown twice.
      expect(answer.querySelector(".answer-text")).toBeNull();
      expect(answer.querySelectorAll(".main-text")).toHaveLength(1);
      expect(answer.querySelector(".gram")!.textContent).toBe("inom · drink");
    });
  });
});

// tunatale-h0q3.81. A sentence, drill or exercise card is its "TT Sentence" note, drawn through the
// notetype's own template (render.test.ts proves that template renders as Anki renders it). These
// payloads are the parity fixture's, the fields the backend serves for each kind.
describe("a card drawn from its note (h0q3.81)", () => {
  const note = (name: string) => {
    const c = fixture.cases.find((x) => x.name === name)!;
    return { fields: c.fields, ord: c.ord };
  };
  const make = (name: string) =>
    makeSRSItemDetail({
      text: "Nâa ba si Místir Abáya?",
      translation: "Is Mr. Abaya there?",
      card_type: "cloze",
      source_sentence: "{{c1::Nâa ba si Místir Abáya?}}",
      audio_url: "/api/srs/media/old-path.mp3",
      sentence_note: note(name),
    });
  const show = (name: string, revealed = false) => {
    const view = render(DrillCard, { item: make(name), direction: "production", onRate: vi.fn() });
    if (revealed) fireEvent.click(view.getByText("Show"));
    return view;
  };
  const sources = (root: ParentNode) =>
    [...root.querySelectorAll<HTMLElement>(".replay-button")].map((b) => b.dataset.src);

  it("front: the notetype's front, no English, and none of the old card's parts", () => {
    const { container } = show("one-word-blank");
    const body = container.querySelector(".tt-note .tt-card.tt-front")!;
    expect(body.querySelector(".tt-them .tt-text")!.textContent).toBe("Únsa may átò?");
    expect(body.querySelector(".cloze")!.textContent).toBe("[...]");
    expect(body.querySelector(".tt-you .tt-who")!.textContent).toBe("Ínting");
    expect(container.textContent).not.toContain("Is Mr. Abaya");
    expect(container.querySelector(".tt-back")).toBeNull();
  });

  it("back: the back template replaces the front, so the line shows once and there is no answer block", async () => {
    const { container, getByText } = show("one-word-blank");
    await fireEvent.click(getByText("Show"));
    expect(container.querySelector(".tt-front")).toBeNull();
    expect(container.querySelectorAll(".tt-line")).toHaveLength(1);
    expect(container.querySelector(".tt-line .tt-text")!.textContent).toBe(
      "Nâa ba si Místir Abáya?",
    );
    expect(container.querySelector(".tt-en")!.textContent).toBe("Is Mr. Abaya there?");
    expect(container.querySelector("hr.answer-divider")).toBeNull();
    expect(container.querySelector(".answer")).toBeNull();
    expect(container.querySelector(".ratings")).not.toBeNull();
  });

  // tunatale-h0q3.46: the pitch line leads the English field, which only the back template shows.
  it("the pitch line is on the back only, served by TT", async () => {
    const base = note("one-word-blank");
    const pitch =
      '<img class="tt-pitch" style="display:block;max-width:100%" src="pitch_0123456789ab.svg">';
    const item = {
      ...make("one-word-blank"),
      sentence_note: { ...base, fields: { ...base.fields, English: pitch + base.fields.English } },
    };
    const { container, getByText } = render(DrillCard, {
      item,
      direction: "production",
      onRate: vi.fn(),
    });
    expect(container.querySelector(".tt-pitch")).toBeNull();
    await fireEvent.click(getByText("Show"));
    const img = container.querySelector<HTMLImageElement>(".tt-en img.tt-pitch")!;
    expect(img.getAttribute("src")).toBe("/api/srs/media/pitch_0123456789ab.svg");
    expect(img.style.maxWidth).toBe("100%");
    expect(container.querySelector(".tt-en")!.textContent).toBe("Is Mr. Abaya there?");
  });

  it("one play button per [sound:], each naming its own file, on both sides", async () => {
    const { container, getByText } = show("substitution-drill");
    expect(sources(container)).toEqual([
      "/api/srs/media/drill_answer_0.mp3",
      "/api/srs/media/drill_cue_1.mp3",
    ]);
    await fireEvent.click(getByText("Show"));
    expect(sources(container)).toEqual([
      "/api/srs/media/drill_answer_0.mp3",
      "/api/srs/media/drill_cue_1.mp3",
      "/api/srs/media/drill_answer_1.mp3",
    ]);
  });

  it("the front's clips autoplay in order; the back autoplays the answer", async () => {
    const { container, getByText } = show("substitution-drill");
    const audio = () => container.querySelector("audio")!;
    expect(audio().getAttribute("src")).toBe("/api/srs/media/drill_answer_0.mp3");
    expect(audio().autoplay).toBe(true);
    await fireEvent.ended(audio());
    expect(audio().getAttribute("src")).toBe("/api/srs/media/drill_cue_1.mp3");
    await fireEvent.ended(audio()); // the last clip: nothing after it
    expect(audio().getAttribute("src")).toBe("/api/srs/media/drill_cue_1.mp3");
    await fireEvent.click(getByText("Show"));
    expect(audio().getAttribute("src")).toBe("/api/srs/media/drill_answer_1.mp3");
  });

  it("a play button plays its own file; pressed again, the same clip restarts; a refused play is swallowed", async () => {
    const play = vi
      .spyOn(HTMLMediaElement.prototype, "play")
      .mockRejectedValue(new Error("NotAllowedError"));
    const { container } = show("substitution-drill");
    const [first, second] = container.querySelectorAll<HTMLElement>(".replay-button");
    await fireEvent.click(second);
    const audio = container.querySelector("audio")!;
    expect(audio.getAttribute("src")).toBe("/api/srs/media/drill_cue_1.mp3");
    play.mockClear();
    audio.currentTime = 1;
    await fireEvent.click(second);
    expect(play).toHaveBeenCalledTimes(1);
    expect(audio.currentTime).toBe(0);
    await fireEvent.click(first);
    expect(container.querySelector("audio")!.getAttribute("src")).toBe(
      "/api/srs/media/drill_answer_0.mp3",
    );
    await fireEvent.click(container.querySelector(".tt-text")!); // not a button: nothing changes
    expect(container.querySelector("audio")!.getAttribute("src")).toBe(
      "/api/srs/media/drill_answer_0.mp3",
    );
    play.mockRestore();
  });

  // tunatale-h0q3.105, layout A: each part of the prompt is a row, its play button beside it and
  // its English under it; the answer's bubble the same; each piece once, no table.
  it("layout A: the back's cue bubble shows each part with its English under it, once", async () => {
    const { container, getByText } = show("substitution-drill");
    const rows = () =>
      [...container.querySelectorAll(".tt-them .tt-part")].map((row) => [
        row.querySelector(".replay-button")?.getAttribute("data-src") ?? null,
        row.querySelector(":scope > div > div:first-child")!.textContent,
        row.querySelector(".tt-pe")?.textContent ?? null,
      ]);
    // The front has the same rows: its English is the notetype CSS's to hide (.tt-front .tt-pe).
    expect(rows().map(([src, text]) => [src, text])).toEqual([
      ["/api/srs/media/drill_answer_0.mp3", "Hun er her."],
      ["/api/srs/media/drill_cue_1.mp3", "+ de"],
    ]);
    await fireEvent.click(getByText("Show"));
    expect(rows()).toEqual([
      ["/api/srs/media/drill_answer_0.mp3", "Hun er her.", "She is here."],
      ["/api/srs/media/drill_cue_1.mp3", "+ de", "they"],
    ]);
    // The answer's English is in the answer's bubble too, not below it (owner, 2026-12-22).
    expect(container.querySelector(".tt-line .tt-text > .tt-pe")!.textContent).toBe(
      "They are here.",
    );
    expect(container.querySelector(".tt-en")!.textContent).toBe("");
    expect(container.querySelector(".tt-glosses")).toBeNull();
    expect(container.textContent!.split("She is here.")).toHaveLength(2);
  });

  // tunatale-fcoz (owner, 2026-12-25): the worked pair is two rows, one play button each.
  it("a transformation drill: one row and one play button per sentence", () => {
    const { container } = show("transformation-drill");
    const rows = [...container.querySelectorAll(".tt-them .tt-part")].map((row) => [
      [...row.querySelectorAll(".replay-button")].map((b) => b.getAttribute("data-src")),
      row.querySelector(":scope > div > div:first-child")!.textContent,
    ]);
    expect(rows).toEqual([
      [["/api/srs/media/drill_cue_0.mp3"], "Han er der."],
      [["/api/srs/media/drill_answer_0.mp3"], "→ Hvor er han?"],
      [["/api/srs/media/drill_cue_1.mp3"], "Hun er her. → ?"],
    ]);
  });

  it("a card with no clip on a side has no audio element", () => {
    const { container } = show("same-speaker");
    expect(container.querySelector("audio")).toBeNull();
    expect(container.querySelector(".tt-same")!.textContent).toBe("Inday");
  });

  it("pictures are served by TT", () => {
    const { container } = show("exercise-choices");
    expect(container.querySelector("img.tt-lineart")!.getAttribute("src")).toBe(
      "/api/srs/media/wolff1_p21.png",
    );
  });

  it("a drill's step comes from the note: '2 / 3', no step line of TT's own", () => {
    const { container } = show("substitution-drill");
    expect(container.querySelector(".tt-them .tt-who")!.textContent).toBe("2 / 3");
    expect(container.querySelector(".drill-step")).toBeNull();
  });

  it("Space reveals and then grades Good, as on every card", async () => {
    const onRate = vi.fn().mockResolvedValue(undefined);
    const { container } = render(DrillCard, {
      item: make("one-word-blank"),
      direction: "production",
      onRate,
    });
    await fireEvent.keyDown(window, { key: " " });
    expect(container.querySelector(".tt-back")).not.toBeNull();
    await fireEvent.keyDown(window, { key: " " });
    expect(onRate).toHaveBeenCalledWith("good", expect.any(Number));
  });

  it("a row whose note cannot be built is drawn as the cloze it is", () => {
    const item = { ...make("one-word-blank"), sentence_note: null };
    const { container } = render(DrillCard, { item, direction: "production", onRate: vi.fn() });
    expect(container.querySelector(".tt-note")).toBeNull();
    expect(container.querySelector(".prompt .main-text")!.textContent).toBe("[...]");
  });
});
