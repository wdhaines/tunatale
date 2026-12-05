/**
 * The UI rot guard's verdict on one visible string (tunatale-xqqz.5, design
 * § 1). Pure: tests/ui-strings/classify.test.ts pins every rule (oracle G4).
 *
 * 1. Remove every message t() returned during the test, as a whole word
 *    (letter/digit boundaries, so the message "Listen" leaves "Listened" whole).
 * 2. What is left fails when it contains a frontend source literal: a
 *    multi-word piece anywhere (bounded by non-letters, so `'d late'` matches
 *    "1d late"), a capitalised word standing alone, or — judged on the whole
 *    string — a template skeleton with its holes filled.
 */
import type { Inventory } from "./inventory";

export type Finding = {
  rule: "multi" | "single" | "skeleton";
  literal: string;
  loc: string;
  text: string;
};

const EDGE_NON_WORD = /^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu;
const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const firstRun = (s: string) => s.match(/\p{L}+/u)?.[0] ?? "";

export type Classifier = {
  /** The verdict on `text` given this test's t() outputs; null = clean. */
  check(text: string, outputs: Iterable<string>): Finding | null;
};

export function makeClassifier(inv: Inventory, allow: ReadonlySet<string> = new Set()): Classifier {
  // Multi-word literals indexed by their first letter-run: a residue can only
  // hold a literal whose first word it holds.
  const multiByFirst = new Map<string, Array<{ text: string; loc: string; re: RegExp }>>();
  for (const m of [...inv.multi].sort((a, b) => b.text.length - a.text.length)) {
    const key = firstRun(m.text);
    const re = new RegExp(`(?<!\\p{L})${escapeRe(m.text)}(?!\\p{L})`, "u");
    (multiByFirst.get(key) ?? multiByFirst.set(key, []).get(key)!).push({ ...m, re });
  }
  const single = new Map(inv.single.map((s) => [s.text, s.loc]));
  const skeletons = inv.skeletons.flatMap((s) => {
    const body = s.parts
      .map((p) => (p === null ? "(.+?)" : escapeRe(p.replace(/\s+/g, " ")).replace(/ /g, "\\s*")))
      .join("");
    try {
      return [{ re: new RegExp(`^\\s*${body}\\s*$`, "su"), parts: s.parts, loc: s.loc }];
    } catch {
      return [];
    }
  });
  const outputRe = new Map<string, RegExp>();
  const verdicts = new Map<string, Omit<Finding, "text"> | null>();

  function residue(text: string, outputs: string[]): string {
    let s = text;
    for (const o of outputs) {
      if (!s.includes(o)) continue;
      let re = outputRe.get(o);
      if (!re) outputRe.set(o, (re = new RegExp(`(?<![\\p{L}\\p{N}])${escapeRe(o)}(?![\\p{L}\\p{N}])`, "gu")));
      s = s.replace(re, " ");
    }
    return s.replace(/\s+/g, " ").trim();
  }

  function judge(full: string, res: string): Omit<Finding, "text"> | null {
    const runs = res.match(/\p{L}+/gu) ?? [];
    if (runs.length === 1) {
      const loc = single.get(runs[0]);
      const bare = res.replace(/[^\p{L}\p{N}]/gu, "").replace(/^\p{N}+|\p{N}+$/gu, "");
      if (loc && bare === runs[0]) return { rule: "single", literal: runs[0], loc };
    }
    for (const run of new Set(runs))
      for (const m of multiByFirst.get(run) ?? [])
        if (res.includes(m.text) && m.re.test(res)) return { rule: "multi", literal: m.text, loc: m.loc };
    for (const sk of skeletons)
      if (sk.re.test(full))
        return { rule: "skeleton", literal: sk.parts.map((p) => p ?? "…").join(""), loc: sk.loc };
    return null;
  }

  return {
    check(text, outputs) {
      const outs = [...new Set(outputs)].filter((o) => /\p{L}/u.test(o)).sort((a, b) => b.length - a.length);
      const res = residue(text, outs);
      if (!/\p{L}/u.test(res)) return null;
      if (allow.has(res.replace(EDGE_NON_WORD, ""))) return null;
      const key = `${text}\u0000${res}`;
      let v = verdicts.get(key);
      if (v === undefined) verdicts.set(key, (v = judge(text, res)));
      return v && { ...v, text };
    },
  };
}
