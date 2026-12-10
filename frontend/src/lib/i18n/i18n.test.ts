import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { en } from "./en";
import type { MessageKey, PluralMessage } from "./i18n.svelte";
import {
  formatLocale,
  getLocale,
  messageLocale,
  registerCatalog,
  setLocale,
  setSwitched,
  setTranslateObserver,
  t,
} from "./i18n.svelte";

const CANCEL = "transcript.cancel" as MessageKey;
// A tool-screen key: no catalog carries it, so it is English under any switch (owner 2026-12-03).
const SYNCING = "syncButton.syncing" as MessageKey;
const HOLDS_DAYS = "masteryBands.holdsDays" as MessageKey;
const HOLDS_MONTHS = "masteryBands.holdsMonths" as MessageKey;

const slCatalog = {
  "cards.due": {
    one: "{count} karta zapade",
    two: "{count} kartata zapadeta",
    few: "{count} karte zapadejo",
    other: "{count} kart zapade",
  },
  "cards.greeting": "Pozdravljen {name}!",
} as Partial<Record<MessageKey, PluralMessage | string>>;

afterEach(() => {
  setLocale("en");
  setSwitched(new Set());
});

describe("messageLocale", () => {
  it("is English while a key is not switched, and the catalog's language once it is", () => {
    registerCatalog("sl", slCatalog);
    setLocale("sl");
    const due = "cards.due" as MessageKey;
    expect(messageLocale(due)).toBe("en");
    setSwitched(new Set([due]));
    expect(messageLocale(due)).toBe("sl");
    // A key the catalog lacks stays English even when switched.
    setSwitched(new Set([CANCEL]));
    expect(messageLocale(CANCEL)).toBe("en");
  });
});

describe("formatLocale", () => {
  // Review 2026-12-10 F2 (tunatale-vt7t): the owner's phone formatted a "ceb" date as "10. des.",
  // the device's own Norwegian, because its Intl carries no Cebuano data. A language the browser
  // cannot format in falls back to English, never to the device's language.
  afterEach(() => vi.restoreAllMocks());

  it("keeps a language the browser formats in", () => {
    expect(formatLocale("sl")).toBe("sl");
    expect(formatLocale("en")).toBe("en");
  });

  it("falls back to English when the browser has no dates for the language", () => {
    vi.spyOn(Intl.DateTimeFormat, "supportedLocalesOf").mockReturnValue([]);
    expect(formatLocale("ceb")).toBe("en");
  });

  it("falls back to English when the browser has no numbers for the language", () => {
    vi.spyOn(Intl.NumberFormat, "supportedLocalesOf").mockReturnValue([]);
    expect(formatLocale("ceb")).toBe("en");
  });

  it("asks the browser about exactly the language given", () => {
    const dates = vi.spyOn(Intl.DateTimeFormat, "supportedLocalesOf");
    formatLocale("ceb");
    expect(dates).toHaveBeenCalledWith(["ceb"]);
  });
});

describe("t", () => {
  it("resolves a plain key against the English catalog", () => {
    expect(t(CANCEL)).toBe("Cancel");
    expect(en[CANCEL]).toBe("Cancel");
  });

  it("returns the key itself when the key is unknown", () => {
    expect(t("nope.missing" as MessageKey)).toBe("nope.missing");
  });

  it("returns the key for Object.prototype-adjacent keys", () => {
    for (const key of ["constructor", "__proto__", "toString", "hasOwnProperty"]) {
      expect(t(key as MessageKey)).toBe(key);
    }
  });

  it("selects the English plural form by count", () => {
    expect(t(HOLDS_DAYS, { count: 1 })).toBe("holds ~1 day");
    expect(t(HOLDS_DAYS, { count: 0 })).toBe("holds ~0 days");
    expect(t(HOLDS_DAYS, { count: 2 })).toBe("holds ~2 days");
  });

  it("falls back to the other form when the category has no form, preserving today's ungrammatical English", () => {
    expect(t(HOLDS_MONTHS, { count: 1 })).toBe("holds ~1 months");
  });

  it("uses the other form when count is missing from params entirely", () => {
    expect(t(HOLDS_DAYS)).toBe("holds ~{count} days");
  });

  it("getLocale reflects the current locale, including after setLocale", () => {
    expect(getLocale()).toBe("en");
    setLocale("sl");
    expect(getLocale()).toBe("sl");
  });

  it("selects Slovene plural forms after registerCatalog + setLocale, and falls back to en for missing keys", () => {
    registerCatalog("sl", slCatalog);
    setLocale("sl");
    setSwitched("all");
    expect(t("cards.due" as MessageKey, { count: 1 })).toBe("1 karta zapade");
    expect(t("cards.due" as MessageKey, { count: 2 })).toBe("2 kartata zapadeta");
    expect(t("cards.due" as MessageKey, { count: 3 })).toBe("3 karte zapadejo");
    expect(t("cards.due" as MessageKey, { count: 5 })).toBe("5 kart zapade");
    expect(t(CANCEL)).toBe("Cancel");
  });

  it("interpolates named params into the message", () => {
    registerCatalog("sl", slCatalog);
    setLocale("sl");
    setSwitched("all");
    expect(t("cards.greeting" as MessageKey, { name: "Ana" })).toBe("Pozdravljen Ana!");
  });

  it("leaves a placeholder verbatim when its param is missing", () => {
    registerCatalog("sl", slCatalog);
    setLocale("sl");
    setSwitched("all");
    expect(t("cards.greeting" as MessageKey)).toBe("Pozdravljen {name}!");
  });

  it("leaves a placeholder verbatim when params is given but lacks that key", () => {
    registerCatalog("sl", slCatalog);
    setLocale("sl");
    setSwitched("all");
    expect(t("cards.greeting" as MessageKey, { other: "x" })).toBe("Pozdravljen {name}!");
  });
});

// design-xqqz2-ui-catalogs-2026-12.md § 3 and checks R1-R4: a target entry shows
// only when its key is switched, and the plural rule is the language of the
// message actually resolved. Before this, format() used the global locale even
// for the English fallback: ceb's CLDR `one` covers 2 and sl's covers 101.
const PLUGINS = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../../../backend/app/plugins/languages",
);

function cebMessages(): Partial<Record<MessageKey, PluralMessage | string>> {
  const raw = JSON.parse(readFileSync(`${PLUGINS}/ceb/data/ui_catalog.json`, "utf-8")) as {
    messages: Record<string, { text: PluralMessage | string }>;
  };
  return Object.fromEntries(Object.entries(raw.messages).map(([k, e]) => [k, e.text]));
}

describe("per-key switching (xqqz.2)", () => {
  it("R1: an unswitched English plural keeps English rules under ceb (2 new cards)", () => {
    registerCatalog("ceb", cebMessages());
    setLocale("ceb");
    // A key the ceb catalog lacks: today's format() picked ceb's rule for the English text.
    expect(t("readOutline.keyPhrases", { count: 2 })).toBe("2 key phrases");
    // A key it has, not switched: English, by English rules.
  });

  it("R2: an unswitched English plural keeps English rules under sl (101 key phrases)", () => {
    registerCatalog("sl", slCatalog);
    setLocale("sl");
    expect(t("readOutline.keyPhrases", { count: 101 })).toBe("101 key phrases");
  });

  it("R3: only the switched key shows the target text", () => {
    registerCatalog("ceb", cebMessages());
    setLocale("ceb");
    setSwitched(new Set<MessageKey>(["grade.again"]));
    expect(t("grade.again")).toBe("Usab");
    expect([t("grade.hard"), t("grade.good"), t("grade.easy")]).toEqual(["Hard", "Good", "Easy"]);
  });

  it("R4: with nothing switched every key renders English, catalog registered", () => {
    const ceb = cebMessages();
    registerCatalog("ceb", ceb);
    setLocale("ceb");
    for (const key of Object.keys(ceb) as MessageKey[]) {
      const english = en[key];
      const want = typeof english === "string" ? english : english.other;
      expect(t(key, { count: 5 }).replace("5", "{count}")).toBe(want);
    }
  });

  it("switched 'all' resolves every key the catalog has, and English for the rest", () => {
    registerCatalog("ceb", cebMessages());
    setLocale("ceb");
    setSwitched("all");
    expect(t("grade.hard")).toBe("Lisod");
    expect(t(SYNCING)).toBe("Syncing…");
  });

  it("xqqz.9 F5: a locale change drops the old language's switched set", () => {
    registerCatalog("ceb", cebMessages());
    registerCatalog("sl", { "grade.again": "Znova" } as Partial<Record<MessageKey, string>>);
    setLocale("ceb");
    setSwitched(new Set<MessageKey>(["grade.again"]));
    expect(t("grade.again")).toBe("Usab");
    setLocale("sl");
    expect(t("grade.again")).toBe("Again");
  });

  it("xqqz.9 F5: setting the same locale again keeps the switched set", () => {
    registerCatalog("ceb", cebMessages());
    setLocale("ceb");
    setSwitched(new Set<MessageKey>(["grade.again"]));
    setLocale("ceb");
    expect(t("grade.again")).toBe("Usab");
  });

  it("xqqz.9 F5: the layout preview ('all') survives a locale change", () => {
    registerCatalog("ceb", cebMessages());
    registerCatalog("sl", slCatalog);
    setLocale("ceb");
    setSwitched("all");
    setLocale("sl");
    expect(t("cards.due" as MessageKey, { count: 101 })).toBe("101 karta zapade");
  });

  it("a switched plural takes the target language's rule", () => {
    registerCatalog("sl", slCatalog);
    setLocale("sl");
    setSwitched(new Set(["cards.due" as MessageKey]));
    expect(t("cards.due" as MessageKey, { count: 101 })).toBe("101 karta zapade");
  });
});

describe("setTranslateObserver (rot-guard hook, xqqz.5)", () => {
  afterEach(() => setTranslateObserver(null));

  it("reports each key and the message t() returns", () => {
    const seen: Array<[string, string]> = [];
    setTranslateObserver((key, out) => seen.push([key, out]));
    expect(t(CANCEL)).toBe("Cancel");
    t(HOLDS_DAYS, { count: 3 });
    expect(seen).toEqual([
      [CANCEL, "Cancel"],
      [HOLDS_DAYS, "holds ~3 days"],
    ]);
  });

  it("reports an unknown key as the key it returns", () => {
    const seen: string[] = [];
    setTranslateObserver((_key, out) => seen.push(out));
    expect(t("no.such.key" as MessageKey)).toBe("no.such.key");
    expect(seen).toEqual(["no.such.key"]);
  });

  it("calls nothing once cleared", () => {
    const seen: string[] = [];
    setTranslateObserver((_key, out) => seen.push(out));
    setTranslateObserver(null);
    t(CANCEL);
    expect(seen).toEqual([]);
  });
});

describe("never-switch keys (xqqz.4 S8)", () => {
  const DELETE_ITEM = "cards.confirmDeleteItem" as MessageKey;
  const CONFIRM_DELETE = "curriculum.confirmDelete" as MessageKey;
  const OK = "confirmDialog.confirm" as MessageKey;
  const catalog = {
    [DELETE_ITEM]: "Papason kini?",
    [CONFIRM_DELETE]: "Sigurado, papasa",
    [OK]: "Sige",
  } as Partial<Record<MessageKey, string>>;

  it("stays English when its key is in the switched set", () => {
    registerCatalog("ceb", catalog);
    setLocale("ceb");
    setSwitched(new Set([DELETE_ITEM, CONFIRM_DELETE, OK]));
    expect(t(DELETE_ITEM)).toBe("Delete this item?");
    expect(t(CONFIRM_DELETE)).toBe("Confirm delete");
    expect(t(OK)).toBe("Sige");
  });

  it("stays English under ?ui-preview=all", () => {
    registerCatalog("ceb", catalog);
    setLocale("ceb");
    setSwitched("all");
    expect(t(DELETE_ITEM)).toBe("Delete this item?");
    expect(t(OK)).toBe("Sige");
  });
});
