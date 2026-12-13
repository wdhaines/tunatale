/**
 * /cards shows a learning card's due date as its STUDY day (tunatale-ss5q.3).
 *
 * formatDue rendered every due_at as a UTC date. Right by construction for a
 * review card (due_at is 04:00Z of the due day); wrong for a learning card in
 * the evening west of UTC: due 02:30Z on 09-26 is 22:30 on 09-25 locally,
 * study day 09-25, and it showed "Sep 26".
 */
process.env.TZ = "America/New_York";

import { render } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CardsPage from "./+page.svelte";
import { makeSRSItemDetail } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: {
    listSRSItems: vi.fn(),
    fetchQueueStats: vi.fn(),
    fetchImageCandidates: vi.fn(),
  },
}));

import { api } from "#lib/api.js";
const mockList = vi.mocked(api.listSRSItems);

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.fetchQueueStats).mockResolvedValue({
    new: 0,
    learning: 0,
    review: 0,
    daily_new_cap: 20,
    cap_source: "default",
    fsrs_source: "default",
    daily_review_cap: 100,
    review_cap_source: "default",
  });
  vi.mocked(api.fetchImageCandidates).mockResolvedValue({
    query: "",
    status: "ok",
    candidates: [],
  });
});

describe("cards due date is the study day", () => {
  it("a learning card due late evening local shows that evening's date", async () => {
    mockList.mockResolvedValue({
      items: [
        makeSRSItemDetail({
          id: 1,
          text: "Bog",
          state: "learning",
          due_at: "2026-09-26T02:30:00+00:00",
        }),
      ],
      total: 1,
    });
    const { findByText, queryByText } = render(CardsPage);
    await findByText("Bog");
    expect(await findByText(/Sep\s*25,?\s*2026/)).toBeTruthy();
    expect(queryByText(/Sep\s*26,?\s*2026/)).toBeNull();
  });

  it("a day-level learning step shows its UTC due date, not the evening before (PR #570 F3)", async () => {
    // A 10m step answered 03:55 local on 12-12 crosses 04:00 and is due on day 12-12, stored
    // as that day's representative 04:00Z. Read as an instant it is 23:00 on 12-11 here.
    mockList.mockResolvedValue({
      items: [
        makeSRSItemDetail({
          id: 1,
          text: "Bog",
          state: "learning",
          due_at: "2026-12-12T04:00:00+00:00",
          due_day_level: true,
        }),
        makeSRSItemDetail({
          id: 2,
          text: "Hus",
          state: "relearning",
          due_at: "2026-12-13T04:00:00+00:00",
          due_day_level: true,
        }),
      ],
      total: 2,
    });
    const { findByText, queryByText } = render(CardsPage);
    await findByText("Bog");
    expect(await findByText(/Dec\s*12,?\s*2026/)).toBeTruthy();
    expect(await findByText(/Dec\s*13,?\s*2026/)).toBeTruthy();
    expect(queryByText(/Dec\s*11,?\s*2026/)).toBeNull();
  });

  it("the same instant on an intraday step is still read on the local clock (control)", async () => {
    mockList.mockResolvedValue({
      items: [
        makeSRSItemDetail({
          id: 1,
          text: "Bog",
          state: "learning",
          due_at: "2026-12-12T04:00:00+00:00",
          due_day_level: false,
        }),
      ],
      total: 1,
    });
    const { findByText } = render(CardsPage);
    await findByText("Bog");
    expect(await findByText(/Dec\s*11,?\s*2026/)).toBeTruthy();
  });

  it("a review card keeps its UTC due date (04:00Z convention)", async () => {
    mockList.mockResolvedValue({
      items: [
        makeSRSItemDetail({
          id: 1,
          text: "Bog",
          state: "review",
          due_at: "2026-09-26T04:00:00+00:00",
        }),
      ],
      total: 1,
    });
    const { findByText } = render(CardsPage);
    await findByText("Bog");
    expect(await findByText(/Sep\s*26,?\s*2026/)).toBeTruthy();
  });

  it("a new card shows no due date; a review card beside it keeps its date (Layer 110)", async () => {
    // A new card's due_at is a placeholder the sync no longer refreshes daily, so a
    // date there would read as overdue weeks later. Anki's browser shows a position.
    mockList.mockResolvedValue({
      items: [
        makeSRSItemDetail({
          id: 1,
          text: "Bog",
          state: "new",
          due_at: "2026-12-13T04:00:00+00:00",
        }),
        makeSRSItemDetail({
          id: 2,
          text: "Hus",
          state: "review",
          due_at: "2026-09-26T04:00:00+00:00",
        }),
      ],
      total: 2,
    });
    const { findByText, queryByText, container } = render(CardsPage);
    await findByText("Bog");
    expect(await findByText(/Sep\s*26,?\s*2026/)).toBeTruthy();
    expect(queryByText(/Dec\s*13,?\s*2026/)).toBeNull();
    const newRow = container.querySelector('[data-item-id="1"] .col-due');
    expect(newRow).not.toBeNull();
    expect(newRow!.textContent).toBe("");
  });
});
