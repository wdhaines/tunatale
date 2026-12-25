/**
 * Tests for root +layout.svelte — global nav (Review/Lessons/Cards), the
 * review-count badge, the Sync button, and stats refetch on focus / after sync.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";

// Mutable pathname so individual tests can assert active-link states.
const nav = vi.hoisted(() => ({ pathname: "/" }));
vi.mock("$app/state", () => ({
  page: {
    get url() {
      return { pathname: nav.pathname };
    },
    state: {},
  },
  navigating: { to: null },
}));

const mockGoto = vi.fn();
const mockBeforeNavigate = vi.hoisted(() => vi.fn());
vi.mock("$app/navigation", () => ({
  goto: (...args: unknown[]) => mockGoto(...args),
  beforeNavigate: mockBeforeNavigate,
}));

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  setUnauthorizedHandler: vi.fn(),
  setParkedHandler: vi.fn(),
  setCardStateChangedHandler: vi.fn(),
  api: {
    sendTapLog: vi.fn(),
    getUiSwitched: vi.fn().mockResolvedValue({ keys: [] }),
    peerSync: vi.fn(),
    fetchQueueStats: vi.fn(),
    getRateLimit: vi.fn(),
    probeRateLimit: vi.fn(),
    getAuthStatus: vi.fn().mockResolvedValue({ auth_enabled: false }),
    getMe: vi.fn(),
    login: vi.fn(),
    logout: vi.fn(),
    getLanguages: vi.fn().mockResolvedValue({ languages: [], active: "sl" }),
    getReferencePages: vi.fn().mockResolvedValue({ pages: [] }),
    getLlmHealth: vi.fn().mockResolvedValue({
      healthy: true,
      consecutive_failures: 0,
      last_error: null,
      fallback_allowed: false,
      llm_mode: "mock",
    }),
  },
}));

import { registerCatalog, setLocale, setSwitched, t } from "#lib/i18n/i18n.svelte.js";
import {
  api,
  setCardStateChangedHandler,
  setParkedHandler,
  setUnauthorizedHandler,
} from "#lib/api.js";
import { parkedStore } from "#lib/stores/parked.svelte.js";
import { authStore } from "#lib/stores/auth.svelte.js";
import { syncStore } from "#lib/stores/sync.svelte.js";
import { queueStatsStore } from "#lib/stores/queueStats.svelte.js";
import { themeStore } from "#lib/stores/theme.svelte.js";
import Layout from "./+layout.svelte";

const mockPeerSync = vi.mocked(api.peerSync);
const mockFetchQueueStats = vi.mocked(api.fetchQueueStats);
const mockGetLanguages = vi.mocked(api.getLanguages);
const mockGetAuthStatus = vi.mocked(api.getAuthStatus);
const mockGetMe = vi.mocked(api.getMe);

const RESULT = {
  auth_success: true,
  pull_required: 0,
  push_required: 1,
  tt_push_pull_exit: 0,
  held_sentence_lines: [],
  dry_run: false,
};

function renderLayout() {
  const children = createRawSnippet(() => ({
    render: () => `<div data-testid="slot">page content</div>`,
  }));
  return render(Layout, { props: { children } });
}

beforeEach(async () => {
  vi.clearAllMocks();
  nav.pathname = "/";
  syncStore.notify(null);
  queueStatsStore.set(null); // the badge reads a shared singleton — reset per test
  // jsdom lacks matchMedia; the layout's theme init() needs it.
  (window as unknown as { matchMedia: unknown }).matchMedia = vi.fn(() => ({
    matches: false,
    media: "(prefers-color-scheme: dark)",
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  localStorage.clear();
  themeStore.set("system");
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
  // `authStore` is a module singleton, so it carries state between tests. Reset
  // it to the dev-box shape — gate off, nobody signed in — via its real init.
  mockGetAuthStatus.mockResolvedValue({ auth_enabled: false });
  await authStore.init();
  mockGoto.mockClear();
});

describe("root +layout.svelte", () => {
  // The sticky nav (z-index 50) paints over a word popover (z-index 30), so
  // Tooltip.svelte flips a popover below its word rather than under the chrome.
  // It needs to know where the chrome ends, and the nav wraps to a second row on
  // narrow screens — so the height is MEASURED and published here, not guessed
  // as a constant in the popover.
  it("publishes the nav height as --tt-safe-top for the popover ceiling", () => {
    document.documentElement.style.removeProperty("--tt-safe-top");
    expect(document.documentElement.style.getPropertyValue("--tt-safe-top")).toBe("");
    const { container } = renderLayout();
    expect(container.querySelector("nav.global-nav")).toBeTruthy();
    // jsdom has no layout, so the measured height is 0 — the claim under test is
    // that the layout PUBLISHES a px length at all, not what the number is. The
    // number is geometry and is asserted in tests/tooltip-popover.spec.ts.
    expect(document.documentElement.style.getPropertyValue("--tt-safe-top")).toMatch(/^\d+px$/);
  });

  it("renders the brand and the three nav links with correct hrefs", () => {
    const { getByRole } = renderLayout();
    expect(
      (getByRole("link", { name: "TunaTale" }) as HTMLAnchorElement).getAttribute("href"),
    ).toBe("/");
    expect((getByRole("link", { name: "Review" }) as HTMLAnchorElement).getAttribute("href")).toBe(
      "/review",
    );
    expect((getByRole("link", { name: "Lessons" }) as HTMLAnchorElement).getAttribute("href")).toBe(
      "/",
    );
    expect((getByRole("link", { name: "Cards" }) as HTMLAnchorElement).getAttribute("href")).toBe(
      "/cards",
    );
  });

  // The Reference tab (tunatale-h0q3.47) exists only for a language with pages:
  // the layout asks on every language change and hides the tab on an empty list.
  it("hides the Reference tab for a language with no reference pages", async () => {
    vi.mocked(api.getReferencePages).mockResolvedValue({ pages: [] });
    const { queryByRole } = renderLayout();
    await waitFor(() => expect(api.getReferencePages).toHaveBeenCalled());
    expect(queryByRole("link", { name: "Reference" })).toBeNull();
  });

  it("shows the Reference tab for a language with pages, active on a reference page", async () => {
    nav.pathname = "/reference/verb-chart";
    vi.mocked(api.getReferencePages).mockResolvedValue({
      pages: [{ id: "verb-chart", title: "The verb chart" }],
    });
    const { findByRole } = renderLayout();
    const tab = await findByRole("link", { name: "Reference" });
    expect(tab.getAttribute("href")).toBe("/reference");
    expect(tab.classList.contains("active")).toBe(true);
  });

  it("renders the logo mark inside the brand link", () => {
    const { getByRole } = renderLayout();
    const brand = getByRole("link", { name: "TunaTale" });
    const mark = brand.querySelector("img.brand-mark") as HTMLImageElement;
    expect(mark).toBeTruthy();
    // Decorative: the brand's accessible name stays the wordmark text.
    expect(mark.getAttribute("alt")).toBe("");
  });

  it("renders the Sync with AnkiWeb button in the global nav", () => {
    const { getByText } = renderLayout();
    expect(getByText("Sync with AnkiWeb")).toBeTruthy();
  });

  it("sync button calls peerSync on click", async () => {
    mockPeerSync.mockResolvedValue(RESULT);
    const { getByText } = renderLayout();
    await fireEvent.click(getByText("Sync with AnkiWeb"));
    await waitFor(() => expect(mockPeerSync).toHaveBeenCalledWith(false));
  });

  it("renders page content through children snippet", () => {
    const { getByTestId } = renderLayout();
    expect(getByTestId("slot").textContent).toBe("page content");
  });

  it("renders a Settings link to /settings (prefs moved out of the header)", () => {
    const { getByRole } = renderLayout();
    expect(
      (getByRole("link", { name: "Settings" }) as HTMLAnchorElement).getAttribute("href"),
    ).toBe("/settings");
  });

  it("marks Settings active on the settings path", () => {
    nav.pathname = "/settings";
    const { getByRole } = renderLayout();
    expect(getByRole("link", { name: "Settings" }).className).toContain("active");
  });

  it("no longer renders the theme control in the header", () => {
    const { queryByRole } = renderLayout();
    expect(queryByRole("button", { name: /theme:/i })).toBeNull();
  });

  it("renders the language pill in the header when several languages are configured", async () => {
    mockGetLanguages.mockResolvedValueOnce({
      languages: [
        { code: "sl", name: "Slovene" },
        { code: "no", name: "Norwegian" },
      ],
      active: "no",
      sync_available: false,
    });
    const { findByRole, container } = renderLayout();
    const select = await findByRole("combobox", { name: /active language/i });
    expect(select.closest("nav")).not.toBeNull();
    expect(container.querySelector(".language-code")?.textContent).toBe("NO");
    // The user's call on the phone (hi5y, 2026-09-26): Settings first, then the
    // language pill beside Sync. DOCUMENT_POSITION_FOLLOWING = the pill comes after.
    const gear = container.querySelector(".nav-actions .settings-link")!;
    const pill = select.closest(".nav-actions > *")!;
    expect(gear.compareDocumentPosition(pill) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("has no language pill for a single-language deployment", async () => {
    mockGetLanguages.mockResolvedValueOnce({
      languages: [{ code: "sl", name: "Slovene" }],
      active: "sl",
      sync_available: false,
    });
    const { queryByRole } = renderLayout();
    await waitFor(() => expect(mockGetLanguages).toHaveBeenCalled());
    expect(queryByRole("combobox", { name: /active language/i })).toBeNull();
  });

  // ── active-link states (cover the path-derived booleans) ──────────────────

  it("marks Lessons active on the home path", () => {
    nav.pathname = "/";
    const { getByRole } = renderLayout();
    expect(getByRole("link", { name: "Lessons" }).className).toContain("active");
  });

  it("marks Lessons active on a curriculum path", () => {
    nav.pathname = "/c/abc";
    const { getByRole } = renderLayout();
    expect(getByRole("link", { name: "Lessons" }).className).toContain("active");
  });

  it("marks Review active on the review path", () => {
    nav.pathname = "/review";
    const { getByRole } = renderLayout();
    expect(getByRole("link", { name: "Review" }).className).toContain("active");
  });

  it("marks Cards active on the cards path", () => {
    nav.pathname = "/cards";
    const { getByRole } = renderLayout();
    expect(getByRole("link", { name: "Cards" }).className).toContain("active");
  });

  // ── review-count badge ────────────────────────────────────────────────────

  it("shows the review-count badge after stats load", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 20,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { findByText, container } = renderLayout();
    expect(await findByText("5")).toBeTruthy();
    expect(await findByText("2")).toBeTruthy();
    expect(await findByText("3")).toBeTruthy();
    expect(container.querySelector(".review-badge")).not.toBeNull();
  });

  it("badge updates live when the shared store changes (e.g. a grade on /review)", async () => {
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 20,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { findByText } = renderLayout();
    await findByText("5");

    // The /review page writes the shared store on every grade; the nav must
    // reflect it without waiting for a focus event.
    queueStatsStore.set({
      new: 4,
      learning: 2,
      review: 3,
      daily_new_cap: 20,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });

    expect(await findByText("4")).toBeTruthy();
  });

  it("holds the badge's place while the counts load, without a number", async () => {
    mockFetchQueueStats.mockReturnValue(new Promise(() => {}));
    const { container } = renderLayout();
    expect(container.querySelector(".review-badge")!.textContent).not.toMatch(/\d/);
  });

  it("marks the counts unknown when fetchQueueStats rejects", async () => {
    mockFetchQueueStats.mockRejectedValue(new Error("offline"));
    const { container } = renderLayout();
    await waitFor(() =>
      expect(container.querySelector(".review-badge")!.textContent).toContain("?"),
    );
    expect(container.querySelector(".review-badge")!.textContent).not.toMatch(/\d/);
  });

  it("refetches stats on window focus", async () => {
    mockFetchQueueStats
      .mockResolvedValueOnce({
        new: 5,
        learning: 2,
        review: 3,
        daily_new_cap: 20,
        cap_source: "cache",
        fsrs_source: "cache",
        daily_review_cap: 100,
        review_cap_source: "default",
      })
      .mockResolvedValueOnce({
        new: 9,
        learning: 1,
        review: 4,
        daily_new_cap: 20,
        cap_source: "cache",
        fsrs_source: "cache",
        daily_review_cap: 100,
        review_cap_source: "default",
      });
    const { findByText } = renderLayout();
    await findByText("5");

    window.dispatchEvent(new Event("focus"));

    expect(await findByText("9")).toBeTruthy();
  });

  it("refetches stats after a successful peer sync", async () => {
    const { container } = renderLayout();
    await waitFor(() => expect(container.querySelector(".review-badge")).not.toBeNull());
    const callsBefore = mockFetchQueueStats.mock.calls.length;

    syncStore.notify(RESULT);

    await waitFor(() => {
      expect(mockFetchQueueStats.mock.calls.length).toBeGreaterThan(callsBefore);
    });
  });

  it("stops refetching on focus after unmount (cleanup)", async () => {
    const { container, unmount } = renderLayout();
    await waitFor(() => expect(container.querySelector(".review-badge")).not.toBeNull());
    const callsBefore = mockFetchQueueStats.mock.calls.length;

    unmount();
    window.dispatchEvent(new Event("focus"));
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(mockFetchQueueStats.mock.calls.length).toBe(callsBefore);
  });

  // ── sync_available (Stage 4 — anki_sync plugin capability gate) ───────────

  it("hides the Sync button and review badge when the backend reports sync unavailable", async () => {
    mockGetLanguages.mockResolvedValueOnce({ languages: [], active: "sl", sync_available: false });
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 20,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { queryByText, container } = renderLayout();
    await waitFor(() => expect(queryByText("Sync with AnkiWeb")).toBeNull());
    expect(container.querySelector(".review-badge")).toBeNull();
  });

  it("shows the Sync button and review badge when the backend reports sync available", async () => {
    mockGetLanguages.mockResolvedValueOnce({ languages: [], active: "sl", sync_available: true });
    mockFetchQueueStats.mockResolvedValue({
      new: 5,
      learning: 2,
      review: 3,
      daily_new_cap: 20,
      cap_source: "cache",
      fsrs_source: "cache",
      daily_review_cap: 100,
      review_cap_source: "default",
    });
    const { findByText } = renderLayout();
    await findByText("Sync with AnkiWeb");
    expect(await findByText("5")).toBeTruthy();
  });
});

describe("root +layout.svelte — the session guard", () => {
  it("registers a 401 handler on mount and clears it on unmount", async () => {
    // api.ts holds a single module-level handler. Leaving a dead component's
    // handler installed would redirect through an unmounted layout's store.
    const { unmount } = renderLayout();
    await waitFor(() => expect(setUnauthorizedHandler).toHaveBeenCalled());
    expect(typeof vi.mocked(setUnauthorizedHandler).mock.calls[0][0]).toBe("function");

    unmount();

    expect(setUnauthorizedHandler).toHaveBeenLastCalledWith(null);
  });

  it("sends a logged-out visitor to the login page and fetches nothing", async () => {
    mockGetAuthStatus.mockResolvedValue({ auth_enabled: true });
    mockGetMe.mockRejectedValue(new Error("GET /api/auth/me: "));

    renderLayout();

    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/login"));
    // The point of the guard: the login page is not decorated with a row of
    // failures caused by the very thing it exists to fix.
    expect(mockFetchQueueStats).not.toHaveBeenCalled();
    expect(mockGetLanguages).not.toHaveBeenCalled();
  });

  it("boots the data stores for a signed-in user", async () => {
    mockGetAuthStatus.mockResolvedValue({ auth_enabled: true });
    mockGetMe.mockResolvedValue({ email: "a@b.c" });

    renderLayout();

    await waitFor(() => expect(mockFetchQueueStats).toHaveBeenCalled());
    expect(mockGetLanguages).toHaveBeenCalled();
    expect(mockGoto).not.toHaveBeenCalled();
  });

  it("boots the data stores after a login that happens without a reload", async () => {
    // The login page signs in and navigates client-side, so this layout never
    // remounts. Before this, nothing after the login ever read /api/languages:
    // a learner with no Anki sync still saw the Sync button (the store's
    // fail-open default) until a hard refresh.
    mockGetAuthStatus.mockResolvedValue({ auth_enabled: true });
    mockGetMe.mockRejectedValue(new Error("GET /api/auth/me: "));
    mockGetLanguages.mockResolvedValue({ languages: [], active: "ceb", sync_available: false });
    const { queryByText } = renderLayout();
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/login"));
    expect(mockGetLanguages).not.toHaveBeenCalled();

    vi.mocked(api.login).mockResolvedValue({ email: "learner@example.com" });
    await authStore.login("learner@example.com", "pw");

    await waitFor(() => expect(mockGetLanguages).toHaveBeenCalled());
    await waitFor(() => expect(queryByText("Sync with AnkiWeb")).toBeNull());
    expect(mockFetchQueueStats).toHaveBeenCalled();
  });

  it("re-reads the languages when a different account signs in", async () => {
    mockGetAuthStatus.mockResolvedValue({ auth_enabled: true });
    mockGetMe.mockResolvedValue({ email: "owner@example.com" });
    mockGetLanguages.mockResolvedValue({ languages: [], active: "sl", sync_available: true });
    const { findByText, queryByText } = renderLayout();
    await findByText("Sync with AnkiWeb");

    await authStore.logout();
    mockGetLanguages.mockResolvedValue({ languages: [], active: "ceb", sync_available: false });
    vi.mocked(api.login).mockResolvedValue({ email: "learner@example.com" });
    await authStore.login("learner@example.com", "pw");

    await waitFor(() => expect(queryByText("Sync with AnkiWeb")).toBeNull());
    expect(mockGetLanguages).toHaveBeenCalledTimes(2);
  });

  it("boots the data stores when the deployment has no login at all", async () => {
    // The dev-box shape, and the one the rest of this file's tests run in.
    renderLayout();

    await waitFor(() => expect(mockFetchQueueStats).toHaveBeenCalled());
    expect(mockGoto).not.toHaveBeenCalled();
  });

  it("does not refetch on window focus while a login is required", async () => {
    mockGetAuthStatus.mockResolvedValue({ auth_enabled: true });
    mockGetMe.mockRejectedValue(new Error("GET /api/auth/me: "));
    renderLayout();
    await waitFor(() => expect(mockGoto).toHaveBeenCalledWith("/login"));

    window.dispatchEvent(new Event("focus"));

    expect(mockFetchQueueStats).not.toHaveBeenCalled();
  });

  it("renders no nav and no health banner on the login route", async () => {
    nav.pathname = "/login";

    const { queryByRole, container } = renderLayout();

    expect(queryByRole("link", { name: "TunaTale" })).toBeNull();
    expect(container.querySelector("nav.global-nav")).toBeNull();
    // The page itself still renders — the layout wraps it, it does not replace it.
    expect(container.querySelector('[data-testid="slot"]')).not.toBeNull();
  });

  it("renders no nav and no health banner on the invite route", async () => {
    // An invitee is not signed in yet, so every nav destination would bounce
    // them and the health banner reports on a backend they cannot reach.
    nav.pathname = "/invite";

    const { queryByRole, container } = renderLayout();

    expect(queryByRole("link", { name: "TunaTale" })).toBeNull();
    expect(container.querySelector("nav.global-nav")).toBeNull();
    expect(container.querySelector('[data-testid="slot"]')).not.toBeNull();
  });
});

describe("mediatrace URL switch", () => {
  it("?mediatrace=on enables the on-device media trace", async () => {
    window.history.replaceState(null, "", "/?mediatrace=on");
    const { unmount } = renderLayout();
    await waitFor(() => expect(localStorage.getItem("mediaTrace")).toBe("on"));
    unmount();
    window.history.replaceState(null, "", "/");
  });

  it("?mediatrace=off disables it", async () => {
    window.history.replaceState(null, "", "/?mediatrace=off");
    const { unmount } = renderLayout();
    await waitFor(() => expect(localStorage.getItem("mediaTrace")).toBe("off"));
    unmount();
    window.history.replaceState(null, "", "/");
  });

  it("?mediatrace=on&src=car records what was sending the buttons", async () => {
    // A car head unit, a headset and the notification shade are
    // indistinguishable in the log, so the source has to be declared.
    window.history.replaceState(null, "", "/?mediatrace=on&src=car");
    const { unmount } = renderLayout();
    await waitFor(() => expect(localStorage.getItem("mediaTraceSource")).toBe("car"));
    unmount();
    window.history.replaceState(null, "", "/");
  });

  it("src without mediatrace=on is still recorded, so the order of the two does not matter", async () => {
    localStorage.setItem("mediaTrace", "on");
    window.history.replaceState(null, "", "/?src=headset");
    const { unmount } = renderLayout();
    await waitFor(() => expect(localStorage.getItem("mediaTraceSource")).toBe("headset"));
    unmount();
    window.history.replaceState(null, "", "/");
  });

  it("an absent src leaves a previously declared source alone", async () => {
    localStorage.setItem("mediaTraceSource", "car");
    window.history.replaceState(null, "", "/?mediatrace=on");
    const { unmount } = renderLayout();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(localStorage.getItem("mediaTraceSource")).toBe("car");
    unmount();
    window.history.replaceState(null, "", "/");
  });

  it("an absent ?mediatrace leaves the key untouched", async () => {
    localStorage.setItem("mediaTrace", "on");
    window.history.replaceState(null, "", "/");
    const { unmount } = renderLayout();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(localStorage.getItem("mediaTrace")).toBe("on");
    unmount();
    window.history.replaceState(null, "", "/");
  });
});

describe("root +layout.svelte — parked (tunatale-qyw0)", () => {
  const LAPTOP = "https://my-mac.tail1234.ts.net:5273";

  beforeEach(() => parkedStore.clear());

  it("registers a parked handler that records where TunaTale is", () => {
    renderLayout();
    const handler = vi.mocked(setParkedHandler).mock.calls[0][0] as (url: string) => void;
    handler(LAPTOP);
    expect(parkedStore.at).toBe(LAPTOP);
  });

  it("while parked, shows only the parked page, linking to the live instance", async () => {
    const { container, getByRole, queryByTestId } = renderLayout();
    parkedStore.set(LAPTOP);
    await waitFor(() => expect(getByRole("link", { name: LAPTOP })).toBeTruthy());
    expect(getByRole("link", { name: LAPTOP }).getAttribute("href")).toBe(LAPTOP);
    // Nothing that could be studied on: no page content, no nav, no Sync.
    expect(queryByTestId("slot")).toBeNull();
    expect(container.querySelector(".global-nav")).toBeNull();
  });

  it("a non-http(s) parked_at is shown as text, never as a link", async () => {
    const { findByText, queryByRole } = renderLayout();
    parkedStore.set("javascript:alert(1)");
    expect(await findByText("javascript:alert(1)")).toBeTruthy();
    expect(queryByRole("link", { name: "javascript:alert(1)" })).toBeNull();
  });

  it("unregisters the handler on unmount", () => {
    const { unmount } = renderLayout();
    unmount();
    expect(vi.mocked(setParkedHandler)).toHaveBeenLastCalledWith(null);
  });
});

describe("root +layout.svelte — switched labels (tunatale-xqqz.4)", () => {
  it("asks for the switched labels after a card changes, and stops on unmount", () => {
    const { unmount } = renderLayout();
    const handler = vi.mocked(setCardStateChangedHandler).mock.calls.at(-1)![0] as () => void;
    vi.mocked(api.getUiSwitched).mockClear();
    handler();
    expect(api.getUiSwitched).toHaveBeenCalledTimes(1);
    unmount();
    expect(vi.mocked(setCardStateChangedHandler)).toHaveBeenLastCalledWith(null);
  });

  it("a long-press on a switched label shows its English", () => {
    vi.useFakeTimers();
    try {
      const { unmount } = renderLayout();
      // After the render: the layout's preview init resets the switched set.
      registerCatalog("ceb", { "grade.good": "Maayo" });
      setLocale("ceb");
      setSwitched(new Set(["grade.good"]));
      const label = document.createElement("button");
      label.textContent = t("grade.good");
      document.body.append(label);
      label.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, button: 0 }));
      vi.advanceTimersByTime(450);
      expect(document.querySelector("[data-label-reveal]")?.textContent).toBe("Good");
      unmount();
      expect(document.querySelector("[data-label-reveal]")).toBeNull();
      label.remove();
    } finally {
      setSwitched(new Set());
      setLocale("en");
      vi.useRealTimers();
    }
  });
});

describe("root +layout.svelte — taps are timed (tunatale-xnv9.7)", () => {
  it("sends the wait after a tap that opens a screen, and stops with the layout", async () => {
    vi.mocked(api.sendTapLog).mockClear();
    const { unmount } = render(Layout, {
      props: { children: createRawSnippet(() => ({ render: () => "<p>x</p>" })) },
    });
    const note = mockBeforeNavigate.mock.lastCall![0];
    const nav = {
      type: "link",
      willUnload: false,
      from: { route: { id: "/" }, url: new URL("http://x/") },
      to: { route: { id: "/review" }, url: new URL("http://x/review") },
      complete: Promise.resolve(),
    };
    document.dispatchEvent(new Event("pointerdown"));
    note(nav);
    window.dispatchEvent(new Event("pagehide"));
    expect(api.sendTapLog).toHaveBeenCalledOnce();
    expect(vi.mocked(api.sendTapLog).mock.lastCall![0]).toMatchObject([
      { action: "open", screen: "/", to: "/review" },
    ]);

    unmount();
    document.dispatchEvent(new Event("pointerdown"));
    note(nav);
    window.dispatchEvent(new Event("pagehide"));
    expect(api.sendTapLog).toHaveBeenCalledOnce();
  });
});
