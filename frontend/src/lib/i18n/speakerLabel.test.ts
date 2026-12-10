// A dialogue's speaker label that is not a proper name ("The driver") is a UI
// label like any other: English until its words are known, then the target
// language (owner 2026-12-10, tunatale-h0q3.101, option A).

import { afterEach, describe, expect, it } from "vitest";
import { en } from "./en";
import type { MessageKey } from "./i18n.svelte";
import { registerCatalog, setLocale, setSwitched } from "./i18n.svelte";
import { speakerLabel } from "./speakerLabel";

const DRIVER = "speaker.driver" as MessageKey;

afterEach(() => {
  setLocale("en");
  setSwitched(new Set());
});

describe("speakerLabel", () => {
  it("passes a proper name through as the lesson wrote it", () => {
    expect(speakerLabel("Dodong")).toBe("Dodong");
  });

  it("shows a described speaker in English until its key is switched", () => {
    registerCatalog("ceb", { [DRIVER]: "Drayber" });
    setLocale("ceb");
    expect(speakerLabel("The driver")).toBe("The driver");
  });

  it("shows the target language once the key is switched", () => {
    registerCatalog("ceb", { [DRIVER]: "Drayber" });
    setLocale("ceb");
    setSwitched(new Set([DRIVER]));
    expect(speakerLabel("The driver")).toBe("Drayber");
  });

  it("matches only speaker keys, never another label that reads the same", () => {
    // "Role" is the tab's English; a character called Role is still a name.
    expect(en["lessonPlayer.role" as MessageKey]).toBe("Role");
    setSwitched("all");
    expect(speakerLabel("Role")).toBe("Role");
  });

  it("knows each described speaker of the Wolff lessons", () => {
    const described = [
      "The driver",
      "Dodong's wife",
      "The maid",
      "The woman at the door",
      "The woman on the phone",
      "Mr. Abaya",
      "Mr. Gamelo",
      "Dr. Fernandez",
    ];
    const speakerValues = Object.entries(en)
      .filter(([k]) => k.startsWith("speaker."))
      .map(([, v]) => v);
    expect(speakerValues.sort()).toEqual([...described].sort());
  });
});
