/**
 * The UI rot guard's static half (tunatale-xqqz.5, design § 2 "Template check"
 * and "Locale rule"). The dynamic guard removes every t() output before it
 * looks, so a bare template string that happens to equal a message rendered in
 * the same test slips past it; reading the templates closes that gap.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { parse } from "svelte/compiler";
import { HUMAN_ATTRS } from "./inventory";

export type StaticHit = { loc: string; kind: string; text: string };

const SKIP_FILE = /\.test\.|\.spec\.|\/test\/|test-helpers|node_modules/;
const HAS_WORD = /\p{L}{2}/u;

function lineAt(src: string, offset: number): number {
  let line = 1;
  for (let i = 0; i < offset && i < src.length; i++) if (src.charCodeAt(i) === 10) line++;
  return line;
}

/* eslint-disable @typescript-eslint/no-explicit-any -- svelte's modern AST */
/** String literals that reach the page as text when the expression is shown. */
function textPositionLiterals(expr: any, out: any[]): void {
  if (!expr) return;
  switch (expr.type) {
    case "Literal":
      if (typeof expr.value === "string") out.push(expr);
      break;
    case "ConditionalExpression":
      textPositionLiterals(expr.consequent, out);
      textPositionLiterals(expr.alternate, out);
      break;
    case "LogicalExpression":
      textPositionLiterals(expr.left, out);
      textPositionLiterals(expr.right, out);
      break;
    case "TemplateLiteral":
      for (const q of expr.quasis) out.push({ value: q.value.cooked ?? q.value.raw, start: q.start });
      for (const e of expr.expressions) textPositionLiterals(e, out);
      break;
    case "ArrayExpression":
      for (const e of expr.elements) textPositionLiterals(e, out);
      break;
  }
}

/** Every human-readable literal in one Svelte file's template. */
export function scanTemplate(file: string, src: string): StaticHit[] {
  const hits: StaticHit[] = [];
  const add = (start: number, kind: string, text: string) => {
    const norm = text.replace(/\s+/g, " ").trim();
    if (HAS_WORD.test(norm)) hits.push({ loc: `${file}:${lineAt(src, start)}`, kind, text: norm });
  };
  const visit = (node: any): void => {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) {
      node.forEach(visit);
      return;
    }
    if (node.type === "Text") add(node.start, "text", node.data);
    if (node.type === "ExpressionTag") {
      const lits: any[] = [];
      textPositionLiterals(node.expression, lits);
      for (const l of lits) add(l.start, "expr", l.value);
    }
    if (node.type === "EachBlock") {
      const lits: any[] = [];
      if (node.expression?.type === "ArrayExpression") textPositionLiterals(node.expression, lits);
      for (const l of lits) add(l.start, "each", l.value);
    }
    if (Array.isArray(node.attributes))
      for (const a of node.attributes) {
        if (a.type !== "Attribute" || !HUMAN_ATTRS.has(a.name) || !Array.isArray(a.value)) continue;
        for (const v of a.value) {
          if (v.type === "Text") add(v.start, `@${a.name}`, v.data);
          if (v.type === "ExpressionTag") {
            const lits: any[] = [];
            textPositionLiterals(v.expression, lits);
            for (const l of lits) add(l.start, `@${a.name}`, l.value);
          }
        }
      }
    for (const [k, v] of Object.entries(node)) {
      if (k === "parent" || k === "metadata" || k === "attributes" || k === "expression") continue;
      if (v && typeof v === "object") visit(v);
    }
  };
  visit(parse(src, { modern: true }).fragment);
  return hits;
}
/* eslint-enable @typescript-eslint/no-explicit-any */

/**
 * A `toLocale*String(` or `new Intl.*(` call whose first argument is neither
 * `formatLocale(getLocale())` nor `formatLocale(messageLocale(key))`: it formats
 * in the browser's language, not the UI's. `messageLocale` is the language one
 * message is shown in, for a value formatted into that message (a date inside an
 * English sentence); `formatLocale` falls back to English where the browser has
 * no data for the language (tunatale-vt7t: a phone formatted Cebuano in its own
 * Norwegian).
 */
export function scanLocaleCalls(file: string, src: string): StaticHit[] {
  const hits: StaticHit[] = [];
  const re =
    /(?:\.toLocale\w*String|new Intl\.\w+)\(\s*(formatLocale\(\s*(?:getLocale\(\)|messageLocale\(\s*['"][\w.]+['"]\s*\))\s*\))?/g;
  for (const m of src.matchAll(re))
    if (!m[1]) hits.push({ loc: `${file}:${lineAt(src, m.index)}`, kind: "locale", text: m[0] });
  return hits;
}

function* walk(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* walk(p);
    else yield p;
  }
}

/** Run both scans over `root/src`; paths are shown relative to `root`. */
export function scanTree(root: string): { template: StaticHit[]; locale: StaticHit[] } {
  const template: StaticHit[] = [];
  const locale: StaticHit[] = [];
  for (const path of walk(join(root, "src"))) {
    const file = relative(root, path);
    if (SKIP_FILE.test(`/${file}`)) continue;
    const src = readFileSync(path, "utf8");
    if (file.endsWith(".svelte")) template.push(...scanTemplate(file, src));
    // The i18n module picks plural rules by the catalog's own language.
    if (/\.(svelte|ts)$/.test(file) && !file.endsWith(".d.ts") && !file.includes("/i18n/"))
      locale.push(...scanLocaleCalls(file, src));
  }
  return { template, locale };
}

const EDGE = /^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu;
/** Edge punctuation off: `· TunaTale` is the brand. */
export const coreText = (text: string) => text.replace(EDGE, "");

/** Allowlist lines that match no static hit: stale, so they fail (G7). */
export function unusedAllowlist<A extends { literal: string }>(allow: A[], hits: StaticHit[]): A[] {
  const used = new Set(hits.map((h) => coreText(h.text)));
  return allow.filter((a) => !used.has(a.literal));
}
