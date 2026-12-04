/**
 * The "Sounds wrong?" button on the Review card (tunatale-n4hj): on a word card's
 * back, under the play button; it opens the report sheet, and a kept take
 * replaces the card's audio at once.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor } from "@testing-library/svelte";
import { makeSRSItemDetail } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: { reportAudio: vi.fn(), drawAudioTake: vi.fn(), decideAudioTake: vi.fn() },
}));

import { api } from "#lib/api.js";
import DrillCard from "./DrillCard.svelte";

const onRate = vi.fn().mockResolvedValue(undefined);

function word(overrides = {}) {
  return makeSRSItemDetail({
    id: 7,
    text: "hus",
    translation: "house",
    card_type: "vocab",
    audio_url: "/api/srs/media/tts_hus_old.mp3",
    audio_source: "tts",
    ...overrides,
  });
}

async function reveal(r: { getByRole: (role: string, o: { name: string }) => HTMLElement }) {
  await fireEvent.click(r.getByRole("button", { name: "Show" }));
}

describe("DrillCard: Sounds wrong?", () => {
  beforeEach(() => {
    vi.mocked(api.reportAudio).mockResolvedValue(41);
    vi.mocked(api.drawAudioTake).mockResolvedValue({
      candidate_url: "/api/srs/media/tts_hus_new.mp3",
      candidate_source: "tts",
    });
    vi.mocked(api.decideAudioTake).mockResolvedValue({
      audio_url: "/api/srs/media/tts_hus_new.mp3",
      audio_source: "tts",
    });
  });

  for (const direction of ["production", "recognition"] as const) {
    it(`is on the back of a ${direction} word card, not the front`, async () => {
      const r = render(DrillCard, { item: word(), direction, onRate });
      expect(r.queryByRole("button", { name: "Sounds wrong?" })).toBeNull();
      await reveal(r);
      expect(r.getByRole("button", { name: "Sounds wrong?" })).toBeTruthy();
    });
  }

  it("is not offered on a card with no audio", async () => {
    const r = render(DrillCard, {
      item: word({ audio_url: null }),
      direction: "production",
      onRate,
    });
    await reveal(r);
    expect(r.queryByRole("button", { name: "Sounds wrong?" })).toBeNull();
  });

  it("is not offered on a cloze card", async () => {
    const item = word({ card_type: "cloze", source_sentence: "Jeg har et {{c1::hus}}." });
    const r = render(DrillCard, { item, direction: "production", onRate });
    await reveal(r);
    expect(r.queryByRole("button", { name: "Sounds wrong?" })).toBeNull();
  });

  it("opens the sheet, and a kept take plays from the card", async () => {
    const r = render(DrillCard, { item: word(), direction: "production", onRate });
    await reveal(r);
    await fireEvent.click(r.getByRole("button", { name: "Sounds wrong?" }));
    expect(r.getByRole("dialog")).toBeTruthy();
    await fireEvent.click(r.getByRole("button", { name: "Get a new take" }));
    await waitFor(() => r.getByRole("button", { name: "Keep new" }));
    await fireEvent.click(r.getByRole("button", { name: "Keep new" }));
    await waitFor(() => expect(r.queryByRole("dialog")).toBeNull());
    const cardAudio = r.container.querySelector(".drill-card audio");
    expect(cardAudio?.getAttribute("src")).toBe("/api/srs/media/tts_hus_new.mp3");
  });

  it("the card's grade keys are off while the sheet is open", async () => {
    const rate = vi.fn().mockResolvedValue(undefined);
    const r = render(DrillCard, { item: word(), direction: "production", onRate: rate });
    await reveal(r);
    await fireEvent.click(r.getByRole("button", { name: "Sounds wrong?" }));
    await fireEvent.keyDown(window, { key: "3" });
    await fireEvent.keyDown(window, { key: " " });
    expect(rate).not.toHaveBeenCalled();
    await fireEvent.click(r.getByRole("button", { name: "Cancel" }));
    await fireEvent.keyDown(window, { key: "3" });
    expect(rate).toHaveBeenCalled(); // control: the same key grades once it is closed
  });

  it("cancel closes the sheet and leaves the card as it was", async () => {
    const r = render(DrillCard, { item: word(), direction: "production", onRate });
    await reveal(r);
    await fireEvent.click(r.getByRole("button", { name: "Sounds wrong?" }));
    await fireEvent.click(r.getByRole("button", { name: "Cancel" }));
    expect(r.queryByRole("dialog")).toBeNull();
    expect(r.container.querySelector(".drill-card audio")?.getAttribute("src")).toBe(
      "/api/srs/media/tts_hus_old.mp3",
    );
  });
});
