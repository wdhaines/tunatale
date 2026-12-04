import { afterEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/svelte";

vi.mock("#lib/stores/language.svelte.js", () => ({
  languageStore: { name: "Cebuano" },
}));

import { setSwitched } from "#lib/i18n/i18n.svelte.js";
import { uiPreview } from "#lib/i18n/uiPreview.svelte.js";
import UiPreviewBanner from "./UiPreviewBanner.svelte";

describe("UiPreviewBanner", () => {
  afterEach(() => {
    sessionStorage.clear();
    setSwitched(new Set());
  });

  it("renders nothing outside the preview", () => {
    uiPreview.init("");
    const { container } = render(UiPreviewBanner);
    expect(container.querySelector(".ui-preview-banner")).toBeNull();
  });

  it("names the language under the preview, so no screenshot passes for the learner's view", () => {
    uiPreview.init("?ui-preview=all");
    const { container } = render(UiPreviewBanner);
    expect(container.querySelector(".ui-preview-banner")?.textContent?.trim()).toBe(
      "Preview: every Cebuano label",
    );
  });
});
