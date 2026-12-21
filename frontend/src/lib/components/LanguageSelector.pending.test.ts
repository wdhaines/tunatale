// The pill before /api/languages answers. Its own file: the store is a module
// singleton, and once settled it never goes back to not knowing.
import { expect, it, vi } from "vitest";
import { render } from "@testing-library/svelte";

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  api: { getLanguages: vi.fn(() => new Promise(() => {})) },
}));

import { languageStore } from "#lib/stores/language.svelte.js";
import LanguageSelector from "./LanguageSelector.svelte";

it("shows the stored code while the languages load, only where there was a choice", () => {
  localStorage.setItem("tt-language", "ceb");
  localStorage.setItem("tt-language-chrome", "{not json");
  void languageStore.init();
  expect(languageStore.pendingCode).toBe("");
  localStorage.setItem("tt-language-chrome", JSON.stringify({ choices: 1, sync: true }));
  void languageStore.init();
  expect(languageStore.pendingCode).toBe("");

  localStorage.setItem("tt-language-chrome", JSON.stringify({ choices: 3, sync: false }));
  void languageStore.init();
  expect(languageStore.syncAvailable).toBe(false);
  const { getByTestId, queryByRole } = render(LanguageSelector);
  expect(getByTestId("language-pending").textContent).toBe("CEB");
  expect(queryByRole("combobox")).toBeNull();

  localStorage.removeItem("tt-language");
  void languageStore.init();
  expect(languageStore.pendingCode).toBe("");
});
