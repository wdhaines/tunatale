import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  api: { getLanguages: vi.fn(), getUiCatalog: vi.fn(), getUiSwitched: vi.fn() },
  setCardStateChangedHandler: vi.fn(),
}));

import { api } from "#lib/api.js";
import { languageStore } from "#lib/stores/language.svelte.js";
import { getLocale, setLocale, setSwitched, t } from "#lib/i18n/i18n.svelte.js";

const mockGet = vi.mocked(api.getLanguages);
const mockCatalog = vi.mocked(api.getUiCatalog);
const mockSwitched = vi.mocked(api.getUiSwitched);
const NO_CATALOG = { locale: "en", messages: {} };
const TWO = {
  languages: [
    { code: "sl", name: "Slovene" },
    { code: "no", name: "Norwegian" },
  ],
  active: "sl",
  sync_available: true,
};

describe("languageStore", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.removeItem("tt-language");
    mockCatalog.mockResolvedValue(NO_CATALOG);
    mockSwitched.mockResolvedValue({ keys: [] });
  });
  afterEach(() => {
    localStorage.removeItem("tt-language");
    setLocale("en");
    setSwitched(new Set());
  });

  it("init populates options + code from the backend and persists", async () => {
    mockGet.mockResolvedValue(TWO);
    await languageStore.init();
    expect(languageStore.options.map((o) => o.code)).toEqual(["sl", "no"]);
    expect(languageStore.code).toBe("sl");
    expect(localStorage.getItem("tt-language")).toBe("sl");
  });

  it("init honors a stored choice that is still configured", async () => {
    localStorage.setItem("tt-language", "no");
    mockGet.mockResolvedValue(TWO);
    await languageStore.init();
    expect(languageStore.code).toBe("no");
    expect(languageStore.name).toBe("Norwegian");
  });

  it("init ignores a stored choice that is no longer configured (uses backend active)", async () => {
    localStorage.setItem("tt-language", "de");
    mockGet.mockResolvedValue(TWO);
    await languageStore.init();
    expect(languageStore.code).toBe("sl");
  });

  it("init falls back to the stored choice when the backend is unreachable", async () => {
    localStorage.setItem("tt-language", "no");
    mockGet.mockRejectedValue(new Error("down"));
    await languageStore.init();
    expect(languageStore.code).toBe("no");
  });

  it("init falls back to empty when the backend is down and nothing is stored", async () => {
    mockGet.mockRejectedValue(new Error("down"));
    await languageStore.init();
    expect(languageStore.code).toBe("");
  });

  it("set persists the choice and updates code", () => {
    languageStore.set("no");
    expect(languageStore.code).toBe("no");
    expect(localStorage.getItem("tt-language")).toBe("no");
  });

  it("name is empty when the active code matches no option", async () => {
    mockGet.mockResolvedValue({ languages: [], active: "", sync_available: true });
    await languageStore.init();
    expect(languageStore.name).toBe("");
  });

  // ── syncAvailable (Stage 4 — anki_sync plugin capability gate) ────────────

  it("init sets syncAvailable false when the backend reports the plugin unavailable", async () => {
    mockGet.mockResolvedValue({ ...TWO, sync_available: false });
    await languageStore.init();
    expect(languageStore.syncAvailable).toBe(false);
  });

  it("init sets syncAvailable true when the backend reports the plugin available", async () => {
    mockGet.mockResolvedValue({ ...TWO, sync_available: true });
    await languageStore.init();
    expect(languageStore.syncAvailable).toBe(true);
  });

  it("init defaults syncAvailable to true when the backend is unreachable (fail open)", async () => {
    mockGet.mockRejectedValue(new Error("down"));
    await languageStore.init();
    expect(languageStore.syncAvailable).toBe(true);
  });

  // ── UI catalog (tunatale-xqqz.2, design § 3) ──────────────────────────────

  it("init loads the active language's UI catalog and takes its locale", async () => {
    mockGet.mockResolvedValue({
      ...TWO,
      languages: [{ code: "ceb", name: "Cebuano" }],
      active: "ceb",
    });
    mockCatalog.mockResolvedValue({ locale: "ceb", messages: { "grade.again": "Usab" } });
    await languageStore.init();
    expect(mockCatalog).toHaveBeenCalledTimes(1);
    expect(getLocale()).toBe("ceb");
    expect(t("grade.again")).toBe("Again"); // registered, not switched
    setSwitched("all");
    expect(t("grade.again")).toBe("Usab");
  });

  it("set loads the newly chosen language's catalog", async () => {
    mockCatalog.mockResolvedValue({ locale: "ceb", messages: {} });
    await languageStore.set("ceb");
    expect(mockCatalog).toHaveBeenCalledTimes(1);
    expect(getLocale()).toBe("ceb");
    mockCatalog.mockResolvedValue(NO_CATALOG);
    await languageStore.set("no");
    expect(getLocale()).toBe("en");
  });

  it("a failed catalog fetch leaves the app in English", async () => {
    setLocale("ceb");
    mockGet.mockResolvedValue(TWO);
    mockCatalog.mockRejectedValue(new Error("down"));
    await languageStore.init();
    expect(languageStore.code).toBe("sl");
    expect(getLocale()).toBe("en");
  });

  it("a slow catalog answer for a language already left is dropped", async () => {
    let answerCeb!: (v: { locale: string; messages: Record<string, string> }) => void;
    mockCatalog.mockReturnValueOnce(new Promise((r) => (answerCeb = r)));
    const first = languageStore.set("ceb");
    mockCatalog.mockResolvedValueOnce(NO_CATALOG);
    await languageStore.set("no");
    answerCeb({ locale: "ceb", messages: {} });
    await first;
    expect(getLocale()).toBe("en");
  });

  it("an unreachable backend loads no catalog", async () => {
    mockGet.mockRejectedValue(new Error("down"));
    await languageStore.init();
    expect(mockCatalog).not.toHaveBeenCalled();
  });
});

describe("languageStore and the switched labels (xqqz.4)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.removeItem("tt-language");
  });
  afterEach(() => {
    localStorage.removeItem("tt-language");
    setLocale("en");
    setSwitched(new Set());
  });

  it("init loads the catalog, then the keys the learner has switched", async () => {
    mockGet.mockResolvedValue({
      languages: [{ code: "ceb", name: "Cebuano" }],
      active: "ceb",
      sync_available: true,
    });
    mockCatalog.mockResolvedValue({
      locale: "ceb",
      messages: { "grade.good": "Maayo", "grade.hard": "Lisod" },
    });
    mockSwitched.mockResolvedValue({ keys: ["grade.good"] });
    await languageStore.init();
    expect(t("grade.good")).toBe("Maayo");
    expect(t("grade.hard")).toBe("Hard");
  });

  it("switching language asks again under the new language", async () => {
    mockCatalog.mockResolvedValue({ locale: "ceb", messages: { "grade.good": "Maayo" } });
    mockSwitched.mockResolvedValue({ keys: [] });
    await languageStore.set("ceb");
    expect(mockSwitched).toHaveBeenCalledTimes(1);
    expect(t("grade.good")).toBe("Good");
  });

  it("a failed catalog asks for no switched keys", async () => {
    mockCatalog.mockRejectedValue(new Error("down"));
    await languageStore.set("ceb");
    expect(mockSwitched).not.toHaveBeenCalled();
  });
});
