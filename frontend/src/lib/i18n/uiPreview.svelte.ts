// The owner's layout instrument (design-xqqz2-ui-catalogs-2026-12.md § 4):
// `?ui-preview=all` on any URL shows every label the active language's catalog
// has, until the tab closes or `?ui-preview=off`. A URL, not a setting: the
// 09-11 decision was "gradual, not a toggle", and a phone's address bar is the
// one affordance the Android layout check has.

import { setSwitched } from "./i18n.svelte";

const STORAGE_KEY = "tt-ui-preview";

let active = $state(false);

function init(search: string): void {
  const flag = new URLSearchParams(search).get("ui-preview");
  if (flag === "all") sessionStorage.setItem(STORAGE_KEY, "all");
  if (flag === "off") sessionStorage.removeItem(STORAGE_KEY);
  active = sessionStorage.getItem(STORAGE_KEY) === "all";
  setSwitched(active ? "all" : new Set());
}

export const uiPreview = {
  get active(): boolean {
    return active;
  },
  init,
};
