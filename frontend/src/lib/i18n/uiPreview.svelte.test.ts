import { afterEach, describe, expect, it } from "vitest";
import { setLocale, registerCatalog, setSwitched, t } from "./i18n.svelte";
import { uiPreview } from "./uiPreview.svelte";

// design-xqqz2-ui-catalogs-2026-12.md § 4: ?ui-preview=all is the owner's
// layout instrument. It lasts the browser session, so it survives navigation.
describe("uiPreview", () => {
  afterEach(() => {
    sessionStorage.clear();
    setSwitched(new Set());
    setLocale("en");
  });

  it("is off by default and switches nothing", () => {
    uiPreview.init("");
    expect(uiPreview.active).toBe(false);
  });

  it("?ui-preview=all switches every catalog key and persists for the session", () => {
    registerCatalog("ceb", { "grade.again": "Usab" });
    setLocale("ceb");
    uiPreview.init("?ui-preview=all");
    expect(uiPreview.active).toBe(true);
    expect(t("grade.again")).toBe("Usab");
    uiPreview.init("?lesson=3");
    expect(uiPreview.active).toBe(true);
    expect(t("grade.again")).toBe("Usab");
  });

  it("?ui-preview=off turns it back off", () => {
    registerCatalog("ceb", { "grade.again": "Usab" });
    setLocale("ceb");
    uiPreview.init("?ui-preview=all");
    uiPreview.init("?ui-preview=off");
    expect(uiPreview.active).toBe(false);
    expect(t("grade.again")).toBe("Again");
  });

  it("an unknown value changes nothing", () => {
    uiPreview.init("?ui-preview=all");
    uiPreview.init("?ui-preview=yes");
    expect(uiPreview.active).toBe(true);
  });
});
