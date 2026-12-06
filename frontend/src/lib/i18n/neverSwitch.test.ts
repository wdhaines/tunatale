import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { en } from "./en";
import { NEVER_SWITCH } from "./neverSwitch";

// xqqz.4 S9: every key passed to confirmDialog() as its message is on the
// never-switch list, so a new confirm message cannot reach a learner in a
// language they are still learning.
const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../..");

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sourceFiles(path);
    return /\.(svelte|ts)$/.test(entry.name) && !entry.name.endsWith(".test.ts") ? [path] : [];
  });
}

/** The message keys of every confirmDialog(t('key'...)) call in *source*, and any call it cannot read. */
export function confirmMessageKeys(source: string): { keys: string[]; unreadable: string[] } {
  const keys: string[] = [];
  const unreadable: string[] = [];
  for (const call of source.matchAll(/confirmDialog\(\s*([^)\s][^)]*)/g)) {
    const key = /^t\(\s*['"]([\w.]+)['"]/.exec(call[1]);
    if (key) keys.push(key[1]);
    else if (!call[1].startsWith("message")) unreadable.push(call[0].slice(0, 60));
  }
  return { keys, unreadable };
}

function missing(files: string[]): string[] {
  const problems: string[] = [];
  for (const file of files) {
    const { keys, unreadable } = confirmMessageKeys(readFileSync(file, "utf-8"));
    for (const key of keys)
      if (!NEVER_SWITCH.has(key as never)) problems.push(`${file}: ${key} is not on NEVER_SWITCH`);
    for (const call of unreadable) problems.push(`${file}: cannot read the message key of ${call}`);
  }
  return problems;
}

describe("never-switch list (S9)", () => {
  it("holds every confirmDialog message key in src", () => {
    const files = sourceFiles(SRC);
    expect(files.length).toBeGreaterThan(100);
    const found = files.flatMap((f) => confirmMessageKeys(readFileSync(f, "utf-8")).keys);
    expect(found).toContain("cards.confirmDeleteItem");
    expect(missing(files)).toEqual([]);
  });

  it("names only real keys", () => {
    for (const key of NEVER_SWITCH) expect(Object.hasOwn(en, key), key).toBe(true);
  });

  it("reports a confirm message that is not on the list", () => {
    expect(
      confirmMessageKeys("await confirmDialog(t('cards.newThing'), { destructive: true })"),
    ).toEqual({
      keys: ["cards.newThing"],
      unreadable: [],
    });
    expect(confirmMessageKeys('if (await confirmDialog(t("x.y", { n }))) go();').keys).toEqual([
      "x.y",
    ]);
  });

  it("reports a call whose message it cannot read", () => {
    expect(confirmMessageKeys("confirmDialog(someText)").unreadable).toEqual([
      "confirmDialog(someText",
    ]);
  });
});
