/**
 * Tests for the unified /review route.
 *
 * Model: the server (`/review-queue`) is the source of truth. The frontend
 * fetches the queue on mount and after every grade, and always renders
 * `queue[0]`. Sibling burying, deferred-learning ordering (pending vs ready),
 * and newSpread are all the server's job. These tests therefore mock
 * `fetchReviewQueue` per call to model what the server would return at each
 * step of the session.
 *
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, screen } from "@testing-library/svelte";
import ReviewPage from "./+page.svelte";

// Mock onMount from svelte - must be before component import. The mock spreads
// the real module so ConfirmDialog's module script can still import mount/unmount.
vi.mock("svelte", async () => {
  const actual = await vi.importActual<typeof import("svelte")>("svelte");
  return {
    ...actual,
    onMount: vi.fn((fn: () => void) => fn()),
  };
});

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  api: {
    getLanguages: vi.fn(),
    fetchQueueStats: vi.fn(),
    fetchReviewQueue: vi.fn(),
    submitDrill: vi.fn(),
  },
}));

import { api } from "#lib/api.js";
import type { ReviewQueueItem } from "#lib/api.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
const mockFetchQueueStats = vi.mocked(api.fetchQueueStats);
const mockFetchReviewQueue = vi.mocked(api.fetchReviewQueue);
const mockSubmitDrill = vi.mocked(api.submitDrill);
import { makeReviewQueueItem } from "../../test/factories";

beforeEach(() => {
  vi.clearAllMocks();
  syncStore.notify(null);
  mockFetchQueueStats.mockResolvedValue({
    new: 0,
    learning: 0,
    review: 0,
    daily_new_cap: 20,
    cap_source: "default",
    fsrs_source: "default",
    daily_review_cap: 100,
    review_cap_source: "default",
  });
  mockFetchReviewQueue.mockResolvedValue({ queue: [] });
  mockSubmitDrill.mockResolvedValue({ new_due_at: "2026-04-25", new_state: "review" });
});

describe("review/+page.svelte", () => {
  it("holds the card's place while the queue loads, and does not say done", () => {
    mockFetchReviewQueue.mockReturnValue(new Promise(() => {}));
    const { container } = render(ReviewPage);
    expect(container.querySelector(".card-section[aria-busy='true'] .sk")).toBeTruthy();
    expect(container.textContent).not.toMatch(/Done for today|\d/);
  });

  it("sets the document title", () => {
    render(ReviewPage);
    expect(document.title).toBe("Review · TunaTale");
  });

  it("shows done state when queue is empty", async () => {
    const { findByText } = render(ReviewPage);
    expect(await findByText(/Done for today/)).toBeTruthy();
  });

  it("renders first queue item", async () => {
    const item = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByText } = render(ReviewPage);
    expect(await findByText("okno")).toBeTruthy();
  });

  it("shows direction badge for current card", async () => {
    const item = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByText } = render(ReviewPage);
    expect(await findByText(/Recognition/i)).toBeTruthy();
  });

  it("calls submitDrill with correct direction and id on rating", async () => {
    const item = makeReviewQueueItem({
      id: 5,
      text: "voda",
      translation: "water",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByRole } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(mockSubmitDrill).toHaveBeenCalledWith(5, "recognition", "good", expect.any(Number));
    const timeMs = mockSubmitDrill.mock.calls[0][3];
    expect(timeMs).toBeGreaterThanOrEqual(0);
    expect(timeMs).toBeLessThanOrEqual(60000);
  });

  it("calls submitDrill with production direction for production cards", async () => {
    const item = makeReviewQueueItem({
      id: 7,
      text: "banka",
      translation: "bank",
      direction: "production",
      word_count: 2,
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByRole } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(mockSubmitDrill).toHaveBeenCalledWith(7, "production", "good", expect.any(Number));
  });

  it("advances to whatever the server returns next after rating", async () => {
    const item1 = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    const item2 = makeReviewQueueItem({
      id: 3,
      text: "hiša",
      translation: "house",
      direction: "recognition",
    });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item1, item2] })
      .mockResolvedValueOnce({ queue: [item2] });
    const { findByRole, findByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByText("hiša")).toBeTruthy();
  });

  it("answer is hidden on the next card after rating (no answer leak)", async () => {
    const item1 = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    const item2 = makeReviewQueueItem({
      id: 3,
      text: "hiša",
      translation: "house",
      direction: "recognition",
    });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item1, item2] })
      .mockResolvedValueOnce({ queue: [item2] });
    const { findByRole, queryByRole } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByRole("button", { name: "Show" })).toBeTruthy();
    expect(queryByRole("button", { name: "Good" })).toBeNull();
  });

  it("keeps the just-graded card in place until the next card loads (no prompt flash)", async () => {
    // Regression: `reviewed` drives the {#key} that resets the DrillCard. If it
    // bumps before the refetch resolves, the card is torn down and rebuilt with
    // the *old* item in its unrevealed state (prompt image jumps back to full
    // size) for the whole network round-trip — a visible flash. The grade must
    // refetch first, then re-key once, so the graded card stays put until the
    // next card is ready.
    const item = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    let resolveSecond!: (value: { queue: ReviewQueueItem[] }) => void;
    const pendingSecond = new Promise<{ queue: ReviewQueueItem[] }>((resolve) => {
      resolveSecond = resolve;
    });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item] })
      .mockReturnValueOnce(pendingSecond);
    const { findByRole, queryByRole } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));

    // Refetch is still in flight: the graded card stays revealed (rating buttons
    // visible), not re-keyed back to an unrevealed "Show" prompt.
    expect(await findByRole("button", { name: "Good" })).toBeTruthy();
    expect(queryByRole("button", { name: "Show" })).toBeNull();

    resolveSecond({ queue: [] });
  });

  it("shows done when server returns empty queue after rating", async () => {
    const item = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item] })
      .mockResolvedValueOnce({ queue: [] });
    const { findByRole, findByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByText(/Done for today/)).toBeTruthy();
  });

  it("says the queue failed; Retry opens the deck again and shows it", async () => {
    mockFetchReviewQueue.mockRejectedValueOnce(new Error("Network error"));
    const { findByText, getByRole, queryByRole } = render(ReviewPage);
    expect(await findByText("Couldn't load your reviews.")).toBeTruthy();
    await fireEvent.click(getByRole("button", { name: "Retry" }));
    expect(await findByText(/Done for today/)).toBeTruthy();
    expect(queryByRole("alert")).toBeNull();
    // The deck never opened, so the retry is still the opening (it advances the cutoff).
    expect(mockFetchReviewQueue).toHaveBeenLastCalledWith({ sessionStart: true });
  });

  it("shows error and stays on card when submitDrill rejects", async () => {
    const item = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    mockSubmitDrill.mockRejectedValue(new Error("Submit failed"));
    const { findByRole, findByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByText("Submit failed")).toBeTruthy();
  });

  it("shows a non-Error submitDrill rejection as text", async () => {
    const item = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    mockSubmitDrill.mockRejectedValue("submit string error");
    const { findByRole, findByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByText("submit string error")).toBeTruthy();
  });

  it("production word_count=1 with image_url shows img element", async () => {
    const item = makeReviewQueueItem({
      id: 10,
      text: "banka",
      translation: "bank",
      direction: "production",
      word_count: 1,
      image_url: "banka.jpg",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByRole } = render(ReviewPage);
    await findByRole("button", { name: "Show" });
    expect(screen.queryByRole("img")).not.toBeNull();
  });

  it("production word_count>1 shows L1 translation as prompt", async () => {
    const item = makeReviewQueueItem({
      id: 11,
      text: "dober dan",
      translation: "good day",
      direction: "production",
      word_count: 2,
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByText } = render(ReviewPage);
    expect(await findByText("good day")).toBeTruthy();
  });

  it("production word_count=1 without image_url shows L1 translation as prompt", async () => {
    const item = makeReviewQueueItem({
      id: 12,
      text: "banka",
      translation: "bank",
      direction: "production",
      word_count: 1,
      image_url: null,
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByText } = render(ReviewPage);
    expect(await findByText("bank")).toBeTruthy();
  });

  // ── queue-stats breakdown display (Anki-style widget) ──────────────

  it("shows Anki-style widget with three counts", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 7,
      learning: 5,
      review: 10,
      daily_new_cap: 30,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { findByText } = render(ReviewPage);
    expect(await findByText("7")).toBeTruthy();
    expect(await findByText("5")).toBeTruthy();
    expect(await findByText("10")).toBeTruthy();
  });

  it("shows source label when cap_source is not anki", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 20,
      cap_source: "default",
      fsrs_source: "default",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { findByText } = render(ReviewPage);
    expect(await findByText(/\(default\)/)).toBeTruthy();
  });

  it("does not show source label when cap_source is cache", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 30,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { queryByText, findByText } = render(ReviewPage);
    await findByText("5");
    expect(queryByText(/\(cache\)/)).toBeFalsy();
  });

  it("shows source label when cap_source is config", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 20,
      cap_source: "config",
      fsrs_source: "default",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { findByText } = render(ReviewPage);
    expect(await findByText(/\(config\)/)).toBeTruthy();
  });

  // ── FSRS source indicator ───────────────────────────────────────────

  it("shows FSRS: defaults when fsrs_source is not cache", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 30,
      cap_source: "cache",
      fsrs_source: "default",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { findByText } = render(ReviewPage);
    expect(await findByText(/FSRS: defaults/)).toBeTruthy();
  });

  it("hides FSRS: defaults on a deck with no Anki sync, where defaults are the design", async () => {
    // A second learner's deck never syncs, so its FSRS parameters are the
    // defaults on purpose (tunatale-98zf.1) — the marker would be noise there.
    const { languageStore } = await import("#lib/stores/language.svelte.js");
    vi.mocked(api.getLanguages).mockResolvedValue({
      languages: [],
      active: "ceb",
      sync_available: false,
    });
    await languageStore.init();
    try {
      mockFetchQueueStats.mockResolvedValue({
        new: 5,
        learning: 2,
        review: 3,
        daily_new_cap: 30,
        cap_source: "cache",
        fsrs_source: "default",
        daily_review_cap: 100,
        review_cap_source: "default",
      });
      const { queryByText, findByText } = render(ReviewPage);
      await findByText("5");
      expect(queryByText(/FSRS:/)).toBeFalsy();
    } finally {
      vi.mocked(api.getLanguages).mockResolvedValue({
        languages: [],
        active: "sl",
        sync_available: true,
      });
      await languageStore.init();
    }
  });

  it("does not show FSRS marker when fsrs_source is cache", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 30,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { queryByText, findByText } = render(ReviewPage);
    await findByText("5");
    expect(queryByText(/FSRS:/)).toBeFalsy();
  });

  // ── server-driven sibling burying ──────────────────────────────────────
  // Sibling-bury is the server's responsibility (proactive bury in queue
  // builder + state=buried after sync). The frontend just renders queue[0].

  it("shows whatever the server returns after grade — sibling absent if server buried it", async () => {
    const prasicRec = makeReviewQueueItem({
      id: 202,
      text: "prašič",
      translation: "pig",
      direction: "recognition",
    });
    const vlakRec = makeReviewQueueItem({
      id: 251,
      text: "vlak",
      translation: "train",
      direction: "recognition",
    });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [prasicRec, vlakRec] })
      .mockResolvedValueOnce({ queue: [vlakRec] }); // server buried prašič production sibling
    const { findByRole, findByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByText("vlak")).toBeTruthy();
  });

  // ── deferred learning (server-driven) ─────────────────────────────────

  it("does not surface a learning card the server placed in pending_learning", async () => {
    // Anki parity: when a learning card's due_at is in the future relative to
    // the server's frozen cutoff, the server puts it at the tail of the queue
    // (after reviews/new). The user sees the next eligible card, not the just-
    // graded card.
    const item1 = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    const item2 = makeReviewQueueItem({ id: 3, text: "hiša", direction: "recognition" });
    const oknoPending = makeReviewQueueItem({
      id: 1,
      text: "okno",
      direction: "recognition",
      state: "learning",
    });
    mockSubmitDrill.mockResolvedValue({
      new_due_at: "2026-04-25",
      new_state: "learning",
      left: 1002,
    });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item1, item2] })
      .mockResolvedValueOnce({ queue: [item2, oknoPending] });
    const { findByRole, findByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Again" }));
    expect(await findByText("hiša")).toBeTruthy();
  });

  it("idle time alone does not preempt the displayed card (Anki parity)", async () => {
    // Anki freezes current_learning_cutoff between grades, so a card whose
    // timer ticks past-due while the user idles must not preempt the current
    // card. Refactored frontend: refetch only happens on grade events, so
    // idle wall-clock advance just doesn't trigger anything.
    vi.useFakeTimers();
    const t0 = Date.parse("2026-05-04T10:00:00Z");
    vi.setSystemTime(t0);

    const item1 = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    const item2 = makeReviewQueueItem({
      id: 3,
      text: "hiša",
      translation: "house",
      direction: "recognition",
    });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item1, item2] })
      .mockResolvedValueOnce({ queue: [item2] });
    mockSubmitDrill.mockResolvedValue({
      new_due_at: new Date(t0 + 60_000).toISOString(),
      new_state: "learning",
      left: 1002,
    });
    const { findByRole, findByText, queryByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Again" }));
    expect(await findByText("hiša")).toBeTruthy();

    // Wall clock advances; no grade, no refetch.
    vi.advanceTimersByTime(60_000 + 100);

    expect(await findByText("hiša")).toBeTruthy();
    expect(queryByText("okno")).toBeNull();
    vi.useRealTimers();
  });

  it("refetches stats and queue after rating", async () => {
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const queueCallsBefore = mockFetchReviewQueue.mock.calls.length;
    const statsCallsBefore = mockFetchQueueStats.mock.calls.length;
    const { findByRole } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(mockFetchReviewQueue.mock.calls.length).toBeGreaterThan(queueCallsBefore);
    expect(mockFetchQueueStats.mock.calls.length).toBeGreaterThan(statsCallsBefore);
  });

  it("mount call passes sessionStart=true; grade refetch does not", async () => {
    // Anki parity: page mount = "deck open", advances the server-side cutoff.
    // Subsequent per-grade refetches must keep the cutoff frozen between grades.
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByRole } = render(ReviewPage);
    await findByRole("button", { name: "Show" });
    expect(mockFetchReviewQueue).toHaveBeenNthCalledWith(1, { sessionStart: true });
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(mockFetchReviewQueue).toHaveBeenNthCalledWith(2, { sessionStart: false });
  });

  it("graduated card (server omits it) does not resurface", async () => {
    mockSubmitDrill.mockResolvedValue({ new_due_at: "2026-04-25", new_state: "review" });
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item] })
      .mockResolvedValueOnce({ queue: [] });
    const { findByRole, findByText } = render(ReviewPage);
    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByText(/Done for today/)).toBeTruthy();
  });

  it("learning card resurfaces when server promotes it past the cutoff", async () => {
    // Mirrors the svetilka/obraz scenario: after grading the next card,
    // the server's cutoff advances, a previously-pending learning card
    // becomes ready, and the next /review-queue puts it at the head.
    const item1 = makeReviewQueueItem({
      id: 1,
      text: "okno",
      translation: "window",
      direction: "recognition",
    });
    const item2 = makeReviewQueueItem({
      id: 3,
      text: "hiša",
      translation: "house",
      direction: "recognition",
    });
    const oknoLearning = makeReviewQueueItem({
      id: 1,
      text: "okno",
      direction: "recognition",
      state: "learning",
    });
    mockSubmitDrill
      .mockResolvedValueOnce({
        new_due_at: "2026-04-25",
        new_state: "learning",
        left: 1002,
      })
      .mockResolvedValueOnce({ new_due_at: "2026-04-25", new_state: "review" });
    mockFetchReviewQueue
      .mockResolvedValueOnce({ queue: [item1, item2] })
      .mockResolvedValueOnce({ queue: [item2, oknoLearning] }) // okno still pending after first grade
      .mockResolvedValueOnce({ queue: [oknoLearning] }); // cutoff advanced; okno now ready
    const { findByRole, findByText } = render(ReviewPage);

    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Again" }));
    expect(await findByText("hiša")).toBeTruthy();

    await fireEvent.click(await findByRole("button", { name: "Show" }));
    await fireEvent.click(await findByRole("button", { name: "Good" }));
    expect(await findByText("okno")).toBeTruthy();
  });

  // ── deep-link to the Cards viewer ──────────────────────────────────────
  // An unobtrusive link from the card under review to its entry in the Cards
  // table. Carries the item id (for precise highlight) plus its text as the
  // search term (so the row lands on the first page of the filtered list).

  it("shows a 'Card details' link to the cards viewer for the current item", async () => {
    const item = makeReviewQueueItem({
      id: 5,
      text: "voda",
      translation: "water",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByRole } = render(ReviewPage);
    const link = await findByRole("link", { name: /card details/i });
    expect(link.getAttribute("href")).toBe("/cards?focus=5&q=voda");
  });

  it("opens the cards link in a new tab (does not leave the review session)", async () => {
    const item = makeReviewQueueItem({
      id: 5,
      text: "voda",
      translation: "water",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByRole } = render(ReviewPage);
    const link = await findByRole("link", { name: /card details/i });
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
  });

  it("url-encodes the search term for multi-word cards", async () => {
    const item = makeReviewQueueItem({
      id: 8,
      text: "dober dan",
      translation: "good day",
      direction: "production",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByRole } = render(ReviewPage);
    const link = await findByRole("link", { name: /card details/i });
    expect(link.getAttribute("href")).toBe("/cards?focus=8&q=dober%20dan");
  });

  it("displays state badge with correct text and class", async () => {
    const item = makeReviewQueueItem({
      id: 1,
      text: "okno",
      state: "learning",
      direction: "recognition",
    });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    const { findByText } = render(ReviewPage);
    const badge = await findByText("learning");
    expect(badge).toBeTruthy();
    expect(badge.className).toContain("state-learning");
  });

  // ── tab-visibility refetch ─────────────────────────────────────────────
  // /queue-stats reads Anki's collection.anki2 directly each call, so it stays
  // fresh as the user grades in Anki — but the widget only sees those numbers
  // if the page refetches. Without a visibility hook, switching back to the TT
  // tab after grading in Anki shows the stale mount-time counts.

  it("refetches stats and queue when the tab becomes visible again", async () => {
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    render(ReviewPage);
    // Wait for mount fetch to settle.
    await screen.findByText("okno");
    const statsCallsBefore = mockFetchQueueStats.mock.calls.length;
    const queueCallsBefore = mockFetchReviewQueue.mock.calls.length;

    // Simulate tab regaining focus after a stint in Anki.
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    // Let the async refetch settle.
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(mockFetchQueueStats.mock.calls.length).toBeGreaterThan(statsCallsBefore);
    expect(mockFetchReviewQueue.mock.calls.length).toBeGreaterThan(queueCallsBefore);
  });

  it("visibility refetch does not advance learning cutoff (sessionStart=false)", async () => {
    // Mid-session tab refocus is not a "deck open" — must not advance the
    // server's frozen learning cutoff, which would surface past-due learning
    // cards mid-screen and diverge from Anki.
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    render(ReviewPage);
    await screen.findByText("okno");

    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    const lastCall = mockFetchReviewQueue.mock.calls.at(-1);
    expect(lastCall).toEqual([{ sessionStart: false }]);
  });

  it("does not refetch when the tab transitions to hidden", async () => {
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    render(ReviewPage);
    await screen.findByText("okno");
    const statsCallsBefore = mockFetchQueueStats.mock.calls.length;

    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(mockFetchQueueStats.mock.calls.length).toBe(statsCallsBefore);
  });

  // A peer-sync rebuilds the server's frozen queue at sync time. The header badge
  // refetches via the layout's syncStore subscription, but the review *body* must
  // refetch too — otherwise the queue shows pre-sync cards until you navigate away
  // and back (user report: "header updates counts but the body doesn't").
  it("refetches stats and queue when a sync completes", async () => {
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    render(ReviewPage);
    await screen.findByText("okno");
    const statsCallsBefore = mockFetchQueueStats.mock.calls.length;
    const queueCallsBefore = mockFetchReviewQueue.mock.calls.length;

    // SyncButton calls syncStore.notify(result) on a successful peer-sync.
    syncStore.notify({ ok: true, pushed: 0, pulled: 1, created: 0, message: "" } as never);
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(mockFetchQueueStats.mock.calls.length).toBeGreaterThan(statsCallsBefore);
    expect(mockFetchReviewQueue.mock.calls.length).toBeGreaterThan(queueCallsBefore);
  });

  it("sync refetch does not advance the learning cutoff (sessionStart=false)", async () => {
    // sync_pull already rebuilt the frozen queue and advanced the cutoff server-side;
    // the body just pulls that result — it must not trigger a second rebuild.
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });
    render(ReviewPage);
    await screen.findByText("okno");

    syncStore.notify({ ok: true, pushed: 0, pulled: 1, created: 0, message: "" } as never);
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(mockFetchReviewQueue.mock.calls.at(-1)).toEqual([{ sessionStart: false }]);
  });
});

describe("review/+page.svelte, the global queue's header", () => {
  it("unscoped review shows global counts in the header widget", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 3,
      learning: 1,
      review: 7,
      daily_new_cap: 20,
      cap_source: "default",
      fsrs_source: "default",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const item = makeReviewQueueItem({ id: 1, text: "okno", direction: "recognition" });
    mockFetchReviewQueue.mockResolvedValue({ queue: [item] });

    const { container } = render(ReviewPage);
    await screen.findByText("okno");

    const widget = container.querySelector(".queue-stats");
    expect(widget).not.toBeNull();
    expect(widget!.querySelector(".new")!.textContent).toBe("3");
    expect(widget!.querySelector(".learning")!.textContent).toBe("1");
    expect(widget!.querySelector(".review")!.textContent).toBe("7");
  });
});

describe("cloze rewrite is not reachable from the drill card (tunatale-keb0)", () => {
  // The "Card details \u2197" link beside the card is the route to it now. Kept as
  // a guard because the control used to live here and its removal is the point.
  it("offers no rewrite control, only the card-details link", async () => {
    mockFetchReviewQueue.mockResolvedValue({
      queue: [
        makeReviewQueueItem({
          id: 42,
          text: "han",
          card_type: "cloze",
          source_sentence: "{{c1::han}} kommer i morgen",
          source_sentence_translation: "he is coming tomorrow",
          direction: "production",
        }),
      ],
    });
    render(ReviewPage);
    await fireEvent.click(await screen.findByRole("button", { name: /show/i }));

    expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
    expect(screen.getByRole("link", { name: /card details/i })).toBeTruthy();
  });
});
