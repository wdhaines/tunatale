/**
 * The UI rot guard's static checks (tunatale-xqqz.5, oracles G5-G7): no bare
 * human-readable text in a Svelte template, every locale-sensitive format call
 * passes the UI locale, and every allowlist line is still used.
 */
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { readAllowlist } from "./ui-strings/inventory";
import { coreText as core, scanLocaleCalls, scanTemplate, scanTree, unusedAllowlist } from "./ui-strings/static-scan";

const FRONTEND = join(dirname(fileURLToPath(import.meta.url)), "..");
const allow = readAllowlist(join(FRONTEND, "tests", "ui-strings-allowlist.txt"));
const allowed = new Set(allow.map((a) => a.literal));
const tree = scanTree(FRONTEND);
const show = (hits: Array<{ loc: string; kind: string; text: string }>) =>
  hits.map((h) => `${h.loc} ${h.kind} ${JSON.stringify(h.text)}`);

describe("Svelte templates (G5)", () => {
  it("hold no human-readable text except the allowlisted brand: use t()", () => {
    expect(show(tree.template.filter((h) => !allowed.has(core(h.text))))).toEqual([]);
  });

  it("every allowlist line is used by some template (G7)", () => {
    expect(unusedAllowlist(allow, tree.template).map((a) => `line ${a.line}: ${a.literal}`)).toEqual([]);
  });

  it("sabotage: an allowlist line no template uses is reported", () => {
    const hits = scanTemplate("Z.svelte", "<title>{page} · TunaTale</title>");
    const stale = [{ literal: "TunaTale" }, { literal: "Gone Brand" }];
    expect(unusedAllowlist(stale, hits)).toEqual([{ literal: "Gone Brand" }]);
  });

  it("sabotage: flags bare text, a bare attribute and literals shown from expressions", () => {
    const src = [
      "<script>let n = 1; let x = true;</script>",
      "<p>Bare words</p>",
      '<button aria-label="Close it">×</button>',
      "<abbr>{x ? 'Wp' : n}</abbr>",
      "{#each ['Understand', 'Produce'] as l (l)}<span>{l}</span>{/each}",
      "<p>{t('k')}</p><i class=\"seg seg-{n}\"></i>",
    ].join("\n");
    expect(show(scanTemplate("X.svelte", src))).toEqual([
      'X.svelte:2 text "Bare words"',
      'X.svelte:3 @aria-label "Close it"',
      'X.svelte:4 expr "Wp"',
      'X.svelte:5 each "Understand"',
      'X.svelte:5 each "Produce"',
    ]);
  });
});

describe("locale-sensitive formatting (G6)", () => {
  it("passes the UI locale, getLocale(), to every toLocale*String / Intl call", () => {
    expect(show(tree.locale)).toEqual([]);
  });

  it("sabotage: flags undefined, a missing argument and a hard-coded locale", () => {
    const src = [
      "d.toLocaleDateString(undefined, { day: 'numeric' });",
      "n.toLocaleString();",
      "new Intl.NumberFormat('en').format(n);",
      "new Intl.NumberFormat(getLocale()).format(n);",
      "d.toLocaleTimeString(getLocale(), {});",
      "d.toLocaleDateString(messageLocale('gradePage.studiedAgain'), {});",
      "d.toLocaleDateString(messageLocale(key), {});",
      "d.toLocaleDateString(formatLocale(getLocale()), {});",
      "d.toLocaleDateString(formatLocale(messageLocale('gradePage.studiedAgain')), {});",
      "d.toLocaleDateString(formatLocale(messageLocale(key)), {});",
      "new Intl.NumberFormat(formatLocale(lang)).format(n);",
    ].join("\n");
    // Every locale goes through formatLocale, which falls back to English where the phone has no
    // data for the language (review 12-10 F2): a bare getLocale() or messageLocale() is a hit.
    // A message's own locale passes when it names its key; a variable key cannot be checked.
    expect(scanLocaleCalls("y.ts", src).map((h) => h.loc)).toEqual([
      "y.ts:1",
      "y.ts:2",
      "y.ts:3",
      "y.ts:4",
      "y.ts:5",
      "y.ts:6",
      "y.ts:7",
      "y.ts:10",
      "y.ts:11",
    ]);
  });
});
