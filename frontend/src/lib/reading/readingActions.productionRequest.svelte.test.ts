/**
 * The reader's "Make a production card" (bd tunatale-dvdm.4): the action asks
 * the backend for the word's production card, then re-reads the transcript, so
 * the popover shows "made at the next sync" instead of the offer.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { api, type TranscriptData } from "#lib/api.js";
import { createReadingActions } from "./readingActions.svelte";
import { makeWordToken } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: {
    requestProduction: vi.fn(),
    getTranscript: vi.fn(),
  },
}));

vi.mock("#lib/stores/queueStats.svelte.js", () => ({
  queueStatsStore: { refresh: vi.fn() },
}));

vi.mock("#lib/components/ConfirmDialog.svelte", () => ({
  confirmDialog: vi.fn(),
}));

const mockRequest = vi.mocked(api.requestProduction);
const mockTranscript = vi.mocked(api.getTranscript);
const REREAD: TranscriptData = { lesson_id: "l1", key_phrases: [], dialogue_lines: [] };

function setup() {
  const setTranscript = vi.fn();
  const setError = vi.fn();
  const actions = createReadingActions({
    contentId: "l1",
    languageCode: "no",
    getTranscript: () => REREAD,
    setTranscript,
    setError,
  });
  return { actions, setTranscript, setError };
}

const word = makeWordToken({ surface: "hus", srs_item_id: 4, production_request: "offer" });

beforeEach(() => {
  vi.clearAllMocks();
  mockTranscript.mockResolvedValue(REREAD);
});

describe("onRequestProduction", () => {
  it("asks for the word's card, then re-reads the transcript", async () => {
    mockRequest.mockResolvedValue({ status: "requested" });
    const { actions, setTranscript, setError } = setup();

    await actions.tooltipActions.onRequestProduction(word);

    expect(mockRequest).toHaveBeenCalledWith(4);
    expect(mockTranscript).toHaveBeenCalledWith("l1");
    expect(setTranscript).toHaveBeenCalledWith(REREAD);
    expect(setError).toHaveBeenLastCalledWith("");
  });

  it("shows the error and keeps the transcript when the ask is refused", async () => {
    mockRequest.mockRejectedValue(new Error("This word already has a production card"));
    const { actions, setTranscript, setError } = setup();

    await actions.tooltipActions.onRequestProduction(word);

    expect(setTranscript).not.toHaveBeenCalled();
    expect(setError).toHaveBeenLastCalledWith(
      expect.stringContaining("already has a production card"),
    );
  });
});
