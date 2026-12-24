/**
 * Tests for /settings — the home for the set-and-forget prefs that used to live
 * in the header: theme and auto-download-on-wifi. The language switcher went
 * back to the header (tunatale-hi5y).
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor } from "@testing-library/svelte";

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  api: {
    getLanguages: vi.fn().mockResolvedValue({ languages: [], active: "sl" }),
    getAuthStatus: vi.fn(),
    getMe: vi.fn(),
    login: vi.fn(),
    logout: vi.fn(),
    sendMediaTrace: vi.fn(),
    getCefrLevel: vi.fn().mockResolvedValue({ level: "A2", source: "plan", label: "" }),
    setCefrLevel: vi.fn(),
  },
  setUnauthorizedHandler: vi.fn(),
}));

const mockGoto = vi.fn();
vi.mock("$app/navigation", () => ({ goto: (...args: unknown[]) => mockGoto(...args) }));

import { api } from "#lib/api.js";
import { themeStore } from "#lib/stores/theme.svelte.js";
import { prefetchPrefStore } from "#lib/stores/prefetchPref.svelte.js";
import { languageStore } from "#lib/stores/language.svelte.js";
import { authStore } from "#lib/stores/auth.svelte.js";
import { registerCatalog, setLocale, setSwitched } from "#lib/i18n/i18n.svelte.js";
import Settings from "./+page.svelte";

const mockGetLanguages = vi.mocked(api.getLanguages);
const mockGetAuthStatus = vi.mocked(api.getAuthStatus);
const mockGetMe = vi.mocked(api.getMe);

async function signIn(): Promise<void> {
  mockGetAuthStatus.mockResolvedValue({ auth_enabled: true });
  mockGetMe.mockResolvedValue({ email: "a@b.c" });
  await authStore.init();
}

beforeEach(async () => {
  vi.clearAllMocks();
  localStorage.clear();
  // jsdom lacks matchMedia; themeStore.set() resolves "system" through it.
  (window as unknown as { matchMedia: unknown }).matchMedia = vi.fn(() => ({
    matches: false,
    media: "(prefers-color-scheme: dark)",
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
  themeStore.set("system");
  prefetchPrefStore.set(true);
  mockGetLanguages.mockResolvedValue({ languages: [], active: "sl", sync_available: true });
  // Reset the auth singleton to the dev-box shape — gate off, nobody signed in.
  // `getMe` is deliberately left unstubbed here: with the gate off the store
  // never calls it, and stubbing it would hide a regression that did.
  mockGetAuthStatus.mockResolvedValue({ auth_enabled: false });
  await authStore.init();
});

describe("/settings", () => {
  it("renders the three theme options with the current one pressed", () => {
    const { getByRole } = render(Settings);
    expect(getByRole("button", { name: /system/i }).getAttribute("aria-pressed")).toBe("true");
    expect(getByRole("button", { name: /light/i }).getAttribute("aria-pressed")).toBe("false");
    expect(getByRole("button", { name: /dark/i }).getAttribute("aria-pressed")).toBe("false");
  });

  it("re-labels the theme options when the language's labels arrive after the page", async () => {
    // A fresh load of /settings renders before the catalog and the switched set land; the
    // options were built once at init, so Light and Dark stayed English (tunatale-aam8.2).
    const { findByRole } = render(Settings);
    registerCatalog("no", { "settings.themeLight": "Lyst", "settings.themeDark": "Mørkt" });
    try {
      setLocale("no");
      setSwitched("all");
      expect(await findByRole("button", { name: /Lyst/ })).toBeTruthy();
      expect(await findByRole("button", { name: /Mørkt/ })).toBeTruthy();
    } finally {
      setSwitched(new Set());
      setLocale("en");
    }
  });

  it("selecting a theme updates the store and the pressed state", async () => {
    const { getByRole } = render(Settings);
    await fireEvent.click(getByRole("button", { name: /dark/i }));
    expect(themeStore.pref).toBe("dark");
    expect(getByRole("button", { name: /dark/i }).getAttribute("aria-pressed")).toBe("true");
    expect(getByRole("button", { name: /system/i }).getAttribute("aria-pressed")).toBe("false");
  });

  it("shows the auto-download toggle as On and flips it Off", async () => {
    const { getByRole } = render(Settings);
    const toggle = getByRole("switch");
    expect(toggle.getAttribute("aria-checked")).toBe("true");
    expect(toggle.textContent).toContain("On");

    await fireEvent.click(toggle);
    expect(prefetchPrefStore.enabled).toBe(false);
    expect(toggle.getAttribute("aria-checked")).toBe("false");
    expect(toggle.textContent).toContain("Off");
  });

  it("has no language switcher even with several languages: it lives in the header", async () => {
    mockGetLanguages.mockResolvedValue({
      languages: [
        { code: "sl", name: "Slovene" },
        { code: "no", name: "Norwegian" },
      ],
      active: "sl",
      sync_available: true,
    });
    await languageStore.init();

    const { queryByRole } = render(Settings);
    expect(queryByRole("heading", { name: "Language" })).toBeNull();
    expect(queryByRole("combobox", { name: /active language/i })).toBeNull();
  });

  it("renders no Account section when the deployment has no login", () => {
    const { queryByRole } = render(Settings);
    expect(queryByRole("heading", { name: /account/i })).toBeNull();
    expect(queryByRole("button", { name: /sign out/i })).toBeNull();
  });

  it("names the signed-in user and offers a way out", async () => {
    await signIn();
    const { getByRole } = render(Settings);
    expect(getByRole("heading", { name: /account/i })).toBeTruthy();
    expect(getByRole("button", { name: /sign out/i })).toBeTruthy();
    const section = getByRole("heading", { name: /account/i }).closest("section")!;
    expect(section.textContent).toContain("a@b.c");
  });

  it("signing out calls the backend and lands on the login page", async () => {
    await signIn();
    vi.mocked(api.logout).mockResolvedValue({ status: "logged out" });
    const { getByRole } = render(Settings);
    await fireEvent.click(getByRole("button", { name: /sign out/i }));
    await waitFor(() => expect(api.logout).toHaveBeenCalled());
    expect(mockGoto).toHaveBeenCalledWith("/login");
  });

  describe("Media button log", () => {
    function seedLog(): void {
      localStorage.setItem("mediaTrace", "on");
      localStorage.setItem("mediaTraceLog", JSON.stringify(["first", "second"]));
    }

    // Owner, 2026-12-20: a ?mediatrace=on address and Copy-and-paste are both
    // awkward on a phone. The section is always here, with its own switch.
    it("is always shown, and Turn on starts the log with no address needed", async () => {
      const { getByRole, queryByRole } = render(Settings);
      expect(getByRole("heading", { name: "Media button log" })).toBeTruthy();
      expect(queryByRole("button", { name: "Send to TunaTale" })).toBeNull();
      await fireEvent.click(getByRole("button", { name: "Turn on" }));
      expect(localStorage.getItem("mediaTrace")).toBe("on");
      expect(getByRole("button", { name: "Send to TunaTale" })).toBeTruthy();
    });

    it("the source buttons say what is sending the buttons, and show which is chosen", async () => {
      seedLog();
      const { getByRole } = render(Settings);
      await fireEvent.click(getByRole("button", { name: "Google voice" }));
      expect(localStorage.getItem("mediaTraceSource")).toBe("voice");
      expect(getByRole("button", { name: "Google voice" }).getAttribute("aria-pressed")).toBe(
        "true",
      );
      expect(getByRole("button", { name: "Car buttons" }).getAttribute("aria-pressed")).toBe(
        "false",
      );
    });

    it("Send posts the source and the entries oldest first, then says how many arrived", async () => {
      seedLog();
      localStorage.setItem("mediaTraceSource", "car");
      vi.mocked(api.sendMediaTrace).mockResolvedValue(2);
      const { getByRole, findByText } = render(Settings);
      await fireEvent.click(getByRole("button", { name: "Send to TunaTale" }));
      expect(api.sendMediaTrace).toHaveBeenCalledWith("car", ["first", "second"]);
      expect(await findByText("Sent 2 entries.")).toBeTruthy();
    });

    it("a failed Send says so", async () => {
      seedLog();
      vi.mocked(api.sendMediaTrace).mockRejectedValue(new Error("offline"));
      const { getByRole, findByRole } = render(Settings);
      await fireEvent.click(getByRole("button", { name: "Send to TunaTale" }));
      expect((await findByRole("alert")).textContent).toContain("offline");
    });

    it("shows the count and the entries newest first when on", () => {
      seedLog();
      const { getByRole, container } = render(Settings);
      const heading = getByRole("heading", { name: "Media button log" });
      expect(heading).toBeTruthy();
      const section = heading.closest("section")!;
      expect(section.textContent).toContain("2 entries");
      expect(container.querySelector(".media-trace")?.textContent).toBe("second\nfirst");
    });

    it("Clear empties the list, the count and the buffer", async () => {
      seedLog();
      const { getByRole, container } = render(Settings);
      await fireEvent.click(getByRole("button", { name: "Clear" }));
      expect(container.querySelector(".media-trace")?.textContent).toBe("");
      expect(localStorage.getItem("mediaTraceLog")).toBeNull();
      const section = getByRole("heading", { name: "Media button log" }).closest("section")!;
      expect(section.textContent).toContain("0 entries");
    });

    it("Copy writes the oldest-first joined entries to the clipboard", async () => {
      seedLog();
      const writeText = vi.fn().mockResolvedValue(undefined);
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText },
        configurable: true,
      });
      const { getByRole } = render(Settings);
      await fireEvent.click(getByRole("button", { name: "Copy" }));
      expect(writeText).toHaveBeenCalledWith("first\nsecond");
    });

    it("Copy with the clipboard missing does not throw", async () => {
      seedLog();
      Object.defineProperty(navigator, "clipboard", {
        value: undefined,
        configurable: true,
      });
      const { getByRole } = render(Settings);
      const copyButton = getByRole("button", { name: "Copy" });
      await fireEvent.click(copyButton);
    });

    it("Copy swallows a rejected clipboard write", async () => {
      seedLog();
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
        configurable: true,
      });
      const { getByRole } = render(Settings);
      const copyButton = getByRole("button", { name: "Copy" });
      await fireEvent.click(copyButton);
    });

    it("a failure that is not an Error still says what it was", async () => {
      seedLog();
      vi.mocked(api.sendMediaTrace).mockRejectedValue("503");
      const { getByRole, findByRole } = render(Settings);
      await fireEvent.click(getByRole("button", { name: "Send to TunaTale" }));
      expect((await findByRole("alert")).textContent).toBe("Couldn't send: 503");
    });

    it("Turn off stops the log and hides its entries", async () => {
      seedLog();
      const { getByRole, container } = render(Settings);
      await fireEvent.click(getByRole("button", { name: "Turn off" }));
      expect(container.querySelector(".media-trace")).toBeNull();
      expect(getByRole("button", { name: "Turn on" })).toBeTruthy();
      expect(localStorage.getItem("mediaTrace")).toBe("off");
    });
  });
});

it("links to the voice command test (tunatale-3g6z)", () => {
  const { getByRole } = render(Settings);
  expect(getByRole("link", { name: "Voice command test" }).getAttribute("href")).toBe(
    "/settings/voice",
  );
});
