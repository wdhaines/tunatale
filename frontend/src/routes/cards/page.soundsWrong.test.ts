/**
 * "Sounds wrong?" lives in the Cards page's row menu (tunatale-d4h5, owner
 * 2026-12-04: "Move sounds wrong into card details"), the page the Review card's
 * "Card details" link opens. Offered on a word card with audio; it opens the
 * report sheet, and a kept take reloads the list so the row carries the new take.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor, screen } from "@testing-library/svelte";
import CardsPage from "./+page.svelte";
import { makeSRSItemDetail } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: {
    listSRSItems: vi.fn(),
    fetchQueueStats: vi.fn(),
    reportAudio: vi.fn(),
    drawAudioTake: vi.fn(),
    decideAudioTake: vi.fn(),
  },
}));

import { api } from "#lib/api.js";
const mockList = vi.mocked(api.listSRSItems);

function word(overrides = {}) {
  return makeSRSItemDetail({
    id: 7,
    text: "hus",
    translation: "house",
    card_type: "vocab",
    audio_url: "/api/srs/media/tts_hus_old.mp3",
    audio_source: "tts",
    audio_redraws: true,
    ...overrides,
  });
}

async function openMenu() {
  await screen.findByText("hus");
  await fireEvent.click(await screen.findByLabelText(/^Actions for hus/));
}

describe("Cards page: Sounds wrong? in the row menu", () => {
  beforeEach(() => {
    mockList.mockReset();
    vi.mocked(api.fetchQueueStats).mockResolvedValue({} as never);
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

  it("is a menu item on a word card with audio", async () => {
    mockList.mockResolvedValue({ items: [word()], total: 1 });
    const r = render(CardsPage);
    await openMenu();
    expect(r.getByRole("menuitem", { name: "Sounds wrong?" })).toBeTruthy();
  });

  it("is not offered on a card with no audio", async () => {
    mockList.mockResolvedValue({ items: [word({ audio_url: null })], total: 1 });
    const r = render(CardsPage);
    await openMenu();
    expect(r.getByRole("menuitem", { name: "Reset" })).toBeTruthy(); // control: the menu is open
    expect(r.queryByRole("menuitem", { name: "Sounds wrong?" })).toBeNull();
  });

  it("is not offered on a cloze card", async () => {
    mockList.mockResolvedValue({
      items: [word({ card_type: "cloze", source_sentence: "Jeg har et {{c1::hus}}." })],
      total: 1,
    });
    const r = render(CardsPage);
    await openMenu();
    expect(r.getByRole("menuitem", { name: "Reset" })).toBeTruthy();
    expect(r.queryByRole("menuitem", { name: "Sounds wrong?" })).toBeNull();
  });

  it("is not offered on an Azure take (a re-draw returns the identical clip)", async () => {
    mockList.mockResolvedValue({ items: [word({ audio_redraws: false })], total: 1 });
    const r = render(CardsPage);
    await openMenu();
    expect(r.getByRole("menuitem", { name: "Reset" })).toBeTruthy(); // control: the menu is open
    expect(r.queryByRole("menuitem", { name: "Sounds wrong?" })).toBeNull();
  });

  it("opens the sheet; keeping a new take closes it and reloads the list", async () => {
    mockList.mockResolvedValue({ items: [word()], total: 1 });
    const r = render(CardsPage);
    await openMenu();
    await fireEvent.click(r.getByRole("menuitem", { name: "Sounds wrong?" }));
    expect(r.getByRole("dialog")).toBeTruthy();
    const loadsBefore = mockList.mock.calls.length;
    await fireEvent.click(r.getByRole("button", { name: "Get a new take" }));
    await waitFor(() => r.getByRole("button", { name: "Keep new" }));
    await fireEvent.click(r.getByRole("button", { name: "Keep new" }));
    await waitFor(() => expect(r.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(mockList.mock.calls.length).toBeGreaterThan(loadsBefore));
  });

  it("cancel closes the sheet without reloading", async () => {
    mockList.mockResolvedValue({ items: [word()], total: 1 });
    const r = render(CardsPage);
    await openMenu();
    await fireEvent.click(r.getByRole("menuitem", { name: "Sounds wrong?" }));
    const loadsBefore = mockList.mock.calls.length;
    await fireEvent.click(r.getByRole("button", { name: "Cancel" }));
    expect(r.queryByRole("dialog")).toBeNull();
    expect(mockList.mock.calls.length).toBe(loadsBefore);
  });
});
