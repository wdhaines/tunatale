// Per-language UI catalogs (tunatale-xqqz.2), checks C1-C4 of
// design-xqqz2-ui-catalogs-2026-12.md § 5. Every
// backend/app/plugins/languages/*/data/ui_catalog.json is read from disk, so a
// new language's catalog is checked the moment its file exists. Citations
// (C5, C6) and the route (C7) are checked in backend/tests/test_ui_catalog.py.

import { readdirSync, readFileSync, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { en } from "./en";

const PLUGINS = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../../../backend/app/plugins/languages",
);

// Owner 2026-12-03 (xqqz.2 comment): tool screens stay English for good.
const TOOL_PREFIXES = [
  "rateLimitWidget",
  "llmActivity",
  "rerender",
  "lessonSourcePanel",
  "manualStory",
  "pipelineCard",
  "proposedBatch",
  "plan",
  "plannerChat",
  "invite",
  "login",
  "presetChangeBanner",
  "parked",
  "lessonPage",
  "syncButton",
  "reviewSessionPage",
  "imageEditModal",
  "llmHealthBanner",
  "planner",
];

type Text = string | Record<string, string>;
type Catalog = { locale: string; messages: Record<string, { text: Text; words: unknown[] }> };

function catalogFiles(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const code of readdirSync(PLUGINS)) {
    const path = join(PLUGINS, code, "data", "ui_catalog.json");
    if (existsSync(path)) out[code] = path;
  }
  return out;
}

function load(code: string): Catalog {
  return JSON.parse(readFileSync(catalogFiles()[code], "utf-8")) as Catalog;
}

const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

/** C1-C4 for one catalog: every fault it finds, in key order. */
export function catalogErrors(catalog: Catalog): string[] {
  const errors: string[] = [];
  const categories = [
    ...new Intl.PluralRules(catalog.locale).resolvedOptions().pluralCategories,
  ].sort();
  for (const [key, entry] of Object.entries(catalog.messages)) {
    if (TOOL_PREFIXES.some((p) => key.startsWith(`${p}.`))) {
      errors.push(`C4 ${key}: a tool screen stays English`);
    }
    if (!Object.hasOwn(en, key)) {
      errors.push(`C1 ${key}: not an en.ts key`);
      continue;
    }
    const english = en[key as keyof typeof en] as Text;
    const englishPlural = typeof english !== "string";
    const targetPlural = typeof entry.text !== "string";
    if (englishPlural !== targetPlural) {
      errors.push(
        `C3 ${key}: ${targetPlural ? "plural" : "string"} where English is ${englishPlural ? "plural" : "a string"}`,
      );
    }
    if (targetPlural) {
      const got = Object.keys(entry.text).sort();
      if (got.join() !== categories.join()) {
        errors.push(
          `C3 ${key}: categories ${got.join("/")} != ${catalog.locale}'s ${categories.join("/")}`,
        );
      }
    }
    const want = placeholders(typeof english === "string" ? english : english.other).join();
    const forms: Record<string, string> =
      typeof entry.text === "string" ? { "": entry.text } : entry.text;
    for (const [category, text] of Object.entries(forms)) {
      if (placeholders(text).join() !== want) {
        errors.push(
          `C2 ${key}${category ? `/${category}` : ""}: placeholders {${placeholders(text).join()}} != {${want}}`,
        );
      }
    }
  }
  return errors;
}

describe("UI catalogs on disk", () => {
  it("finds the Cebuano catalog (a control on the glob)", () => {
    expect(Object.keys(catalogFiles())).toContain("ceb");
  });

  it.each(Object.keys(catalogFiles()))("%s passes C1-C4", (code) => {
    expect(catalogErrors(load(code))).toEqual([]);
  });

  // The lesson page's prev/next pager is learner navigation, not a tool control: it
  // shows the same "Day {position}" the home screen does, so it is translated wherever
  // home.dayN is (owner 2026-12-16, screenshot: "shouldn't day here be adlaw already?").
  it.each(Object.keys(catalogFiles()))(
    "%s translates the lesson pager's day as home.dayN",
    (code) => {
      const { messages } = load(code);
      expect(en["lessonPager.day" as keyof typeof en]).toBe(en["home.dayN"]);
      if (!messages["home.dayN"]) return;
      expect(messages["lessonPager.day"]).toEqual(messages["home.dayN"]);
    },
  );

  it("Cebuano's plural categories are the ones this check enforces", () => {
    // Measured 2026-12-03, Node full ICU: ceb is one/other, sl one/two/few/other.
    expect(new Intl.PluralRules("ceb").resolvedOptions().pluralCategories.sort()).toEqual([
      "one",
      "other",
    ]);
    expect(new Intl.PluralRules("sl").resolvedOptions().pluralCategories.sort()).toEqual([
      "few",
      "one",
      "other",
      "two",
    ]);
    // tl is one/other, and its 'one' covers 2 (aam8.4), so every Tagalog plural keeps {count}
    // in both forms (backend test_a_tagalog_count_reads_the_same_for_every_number).
    expect(new Intl.PluralRules("tl").resolvedOptions().pluralCategories.sort()).toEqual([
      "one",
      "other",
    ]);
    expect([1, 2, 3, 4, 6].map((n) => new Intl.PluralRules("tl").select(n))).toEqual([
      "one",
      "one",
      "one",
      "other",
      "other",
    ]);
  });
});

describe("the checks discriminate (sabotage drills on a copy)", () => {
  const ceb = () => structuredClone(load("ceb"));
  const plural = (c: Catalog) =>
    Object.keys(c.messages).find((k) => typeof c.messages[k].text !== "string")!;

  it("C1 refuses a key en.ts lacks", () => {
    const c = ceb();
    c.messages["grade.nope"] = { text: "Usab", words: [] };
    expect(catalogErrors(c)).toEqual(["C1 grade.nope: not an en.ts key"]);
  });

  it("C2 refuses a dropped placeholder", () => {
    const c = ceb();
    const key = plural(c);
    const text = c.messages[key].text as Record<string, string>;
    text.other = text.other.replace("{count}", "").trim();
    expect(catalogErrors(c)).toEqual([
      expect.stringMatching(new RegExp(`^C2 ${key}/other: placeholders`)),
    ]);
  });

  it("C2 refuses an invented placeholder on a string entry", () => {
    const c = ceb();
    c.messages["grade.again"].text = "Usab {count}";
    expect(catalogErrors(c)).toEqual(["C2 grade.again: placeholders {count} != {}"]);
  });

  it("C3 refuses a missing plural category", () => {
    const c = {
      locale: "sl",
      messages: {
        "readOutline.keyPhrases": {
          text: { one: "{count} a", two: "{count} b", other: "{count} c" },
          words: [],
        },
      },
    };
    expect(catalogErrors(c)).toEqual([
      "C3 readOutline.keyPhrases: categories one/other/two != sl's few/one/other/two",
    ]);
  });

  it("C3 refuses a string where English is plural", () => {
    const c = ceb();
    const key = plural(c);
    c.messages[key].text = "{count}";
    expect(catalogErrors(c)).toEqual([`C3 ${key}: string where English is plural`]);
  });

  it("C4 refuses a tool-screen key", () => {
    const c = ceb();
    c.messages["rateLimitWidget.mock"] = { text: "LLM mock", words: [] };
    expect(catalogErrors(c)).toEqual(["C4 rateLimitWidget.mock: a tool screen stays English"]);
  });
});
