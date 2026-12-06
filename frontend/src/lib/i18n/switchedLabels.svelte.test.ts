import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("#lib/api.js", () => ({
  api: { getUiSwitched: vi.fn() },
  setCardStateChangedHandler: vi.fn(),
}));

import { api, setCardStateChangedHandler } from "#lib/api.js";
import { registerCatalog, setLocale, setSwitched, t } from "./i18n.svelte";
import { refreshSwitched, startSwitchRefresh } from "./switchedLabels.svelte";
import { uiPreview } from "./uiPreview.svelte";

const mockSwitched = vi.mocked(api.getUiSwitched);

// design-xqqz4-switch-rule-2026-12.md § Latch storage: the frontend recomputes the
// switched set on init, after a sync, a grade, a reset or a delete, and when the
// page is shown again (a PWA left open across days).
describe("switched labels", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    registerCatalog("ceb", { "grade.good": "Maayo", "grade.hard": "Lisod" });
    setLocale("ceb");
  });
  afterEach(() => {
    sessionStorage.clear();
    uiPreview.init("");
    setSwitched(new Set());
    setLocale("en");
  });

  it("switches exactly the keys the backend lists", async () => {
    mockSwitched.mockResolvedValue({ keys: ["grade.good"] });
    await refreshSwitched();
    expect(t("grade.good")).toBe("Maayo");
    expect(t("grade.hard")).toBe("Hard");
  });

  it("a later answer that drops a key turns it back to English", async () => {
    mockSwitched.mockResolvedValueOnce({ keys: ["grade.good"] });
    await refreshSwitched();
    mockSwitched.mockResolvedValueOnce({ keys: [] });
    await refreshSwitched();
    expect(t("grade.good")).toBe("Good");
  });

  it("only the newest request lands", async () => {
    let releaseOld: (v: { keys: string[] }) => void = () => {};
    mockSwitched.mockReturnValueOnce(new Promise((r) => (releaseOld = r)));
    mockSwitched.mockResolvedValueOnce({ keys: [] });
    const old = refreshSwitched();
    await refreshSwitched();
    releaseOld({ keys: ["grade.good"] });
    await old;
    expect(t("grade.good")).toBe("Good");
  });

  it("a failed request keeps what is shown", async () => {
    mockSwitched.mockResolvedValueOnce({ keys: ["grade.good"] });
    await refreshSwitched();
    mockSwitched.mockRejectedValueOnce(new Error("down"));
    await refreshSwitched();
    expect(t("grade.good")).toBe("Maayo");
  });

  it("does nothing while ?ui-preview=all is on", async () => {
    uiPreview.init("?ui-preview=all");
    await refreshSwitched();
    expect(mockSwitched).not.toHaveBeenCalled();
    expect(t("grade.hard")).toBe("Lisod");
  });

  it("refreshes when the page becomes visible and when card state changes", async () => {
    mockSwitched.mockResolvedValue({ keys: ["grade.good"] });
    const stop = startSwitchRefresh();
    expect(setCardStateChangedHandler).toHaveBeenCalledTimes(1);
    const handler = vi.mocked(setCardStateChangedHandler).mock.calls[0][0]!;
    handler();
    expect(mockSwitched).toHaveBeenCalledTimes(1);

    Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    expect(mockSwitched).toHaveBeenCalledTimes(1);
    Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
    document.dispatchEvent(new Event("visibilitychange"));
    expect(mockSwitched).toHaveBeenCalledTimes(2);

    stop();
    expect(setCardStateChangedHandler).toHaveBeenLastCalledWith(null);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(mockSwitched).toHaveBeenCalledTimes(2);
  });
});
