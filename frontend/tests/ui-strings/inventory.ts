/**
 * The UI rot guard's source inventory (tunatale-xqqz.5,
 * .beads-tasks/briefs/design-xqqz5-rot-guard-2026-12.md § 1-2).
 *
 * Every string a human could read that sits in frontend source: string
 * literals, template-literal pieces, Svelte template text and the text of
 * human-facing attributes. The dynamic guard (tests/vitest-setup.ts) fails a
 * test whose DOM shows one of these without a t() call behind it. Data (API
 * values, fixtures, Cebuano) never sits in frontend source, which is why the
 * guard needs no rule that recognises data.
 *
 * Built once per vitest run by tests/ui-strings/global-setup.ts and handed to
 * the workers through `provide`/`inject`, so it must stay plain JSON.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { parse } from "svelte/compiler";
import ts from "typescript";

/** A literal with its first source line, as `src/…/File.svelte:12`. */
export type Located = { text: string; loc: string };
/** Static pieces of a template, `null` for each `${…}` / `{…}` hole. */
export type Skeleton = { parts: Array<string | null>; loc: string };

export type Inventory = {
  /** Pieces with a space, ≥2 letter-runs and ≥4 letters; matched anywhere. */
  multi: Located[];
  /** Lone capitalised words (`Understand`); matched only standing alone. */
  single: Located[];
  /** Templates with ≥3 static letters; matched against a whole node. */
  skeletons: Skeleton[];
};

/** Attributes a reader sees or a screen reader speaks. */
export const HUMAN_ATTRS = new Set(["title", "aria-label", "placeholder", "alt", "label"]);

const LETTER_RUN = /\p{L}+/gu;
const EDGE_NON_WORD = /^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu;

// The catalog itself is the sanctioned source; tests, helpers, generated API
// types and a stray `.vite` cache under src/routes/…/node_modules are not UI.
const SKIP_FILE =
  /\.test\.|\.spec\.|\/test\/|test-helpers|\.d\.ts$|api-schema|api-types|node_modules|\/i18n\/en\.ts$/;

type Raw = { file: string; kind: "lit" | "quasi" | "text" | "attr"; attr?: string; text: string; line: number };

function* walk(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) yield* walk(p);
    else yield p;
  }
}

function lineAt(src: string, offset: number): number {
  let line = 1;
  for (let i = 0; i < offset && i < src.length; i++) if (src.charCodeAt(i) === 10) line++;
  return line;
}

function staticLetters(parts: Array<string | null>): number {
  return parts.filter((p): p is string => p !== null).join("").match(/\p{L}/gu)?.length ?? 0;
}

type Sink = { raw: Raw[]; skeletons: Skeleton[] };

function pushSkeleton(sink: Sink, parts: Array<string | null>, loc: string): void {
  if (parts.includes(null) && staticLetters(parts) >= 3) sink.skeletons.push({ parts, loc });
}

/* eslint-disable @typescript-eslint/no-explicit-any -- svelte's modern AST mixes estree and template nodes */
function walkSvelte(node: any, file: string, src: string, sink: Sink): void {
  if (!node || typeof node !== "object") return;
  if (Array.isArray(node)) {
    for (const n of node) walkSvelte(n, file, src, sink);
    return;
  }
  if (node.type === "ImportDeclaration" || node.type === "ExportAllDeclaration") return;
  const line = typeof node.start === "number" ? lineAt(src, node.start) : 0;
  if (node.type === "Literal" && typeof node.value === "string")
    sink.raw.push({ file, kind: "lit", text: node.value, line });
  if (node.type === "TemplateElement")
    sink.raw.push({ file, kind: "quasi", text: node.value.cooked ?? node.value.raw, line });
  if (node.type === "TemplateLiteral") {
    const parts: Array<string | null> = [];
    node.quasis.forEach((q: any, i: number) => {
      parts.push(q.value.cooked ?? q.value.raw);
      if (i < node.expressions.length) parts.push(null);
    });
    pushSkeleton(sink, parts, `${file}:${line}`);
  }
  if (node.type === "Fragment" && Array.isArray(node.nodes)) {
    let run: Array<string | null> = [];
    let runLine = 0;
    const flush = () => {
      pushSkeleton(sink, run, `${file}:${runLine}`);
      run = [];
    };
    for (const c of node.nodes) {
      if (c.type === "Text" || c.type === "ExpressionTag") {
        if (run.length === 0) runLine = lineAt(src, c.start);
        run.push(c.type === "Text" ? c.data : null);
      } else flush();
    }
    flush();
  }
  if (node.type === "Text") sink.raw.push({ file, kind: "text", text: node.data, line });
  if (node.type === "Attribute" && Array.isArray(node.value))
    for (const v of node.value)
      if (v.type === "Text")
        sink.raw.push({ file, kind: "attr", attr: node.name, text: v.data, line: lineAt(src, v.start) });
  for (const [k, v] of Object.entries(node)) {
    if (k === "parent" || k === "metadata" || k === "css" || k === "loc") continue;
    if (v && typeof v === "object") walkSvelte(v, file, src, sink);
  }
}
/* eslint-enable @typescript-eslint/no-explicit-any */

function walkTs(file: string, src: string, sink: Sink): void {
  const sf = ts.createSourceFile(file, src, ts.ScriptTarget.Latest, true);
  const visit = (n: ts.Node): void => {
    if (ts.isImportDeclaration(n) || ts.isExportDeclaration(n)) return;
    const line = sf.getLineAndCharacterOfPosition(n.getStart()).line + 1;
    if (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n))
      sink.raw.push({ file, kind: "lit", text: n.text, line });
    if (ts.isTemplateHead(n) || ts.isTemplateMiddle(n) || ts.isTemplateTail(n))
      sink.raw.push({ file, kind: "quasi", text: n.text, line });
    if (ts.isTemplateExpression(n)) {
      const parts: Array<string | null> = [n.head.text];
      for (const span of n.templateSpans) parts.push(null, span.literal.text);
      pushSkeleton(sink, parts, `${file}:${line}`);
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
}

/** Parse one file's source into the sink. `file` is the path shown in findings. */
export function scanSource(file: string, src: string, sink: Sink): void {
  if (file.endsWith(".svelte")) {
    const ast = parse(src, { modern: true });
    walkSvelte(ast.instance?.content, file, src, sink);
    walkSvelte(ast.module?.content, file, src, sink);
    walkSvelte(ast.fragment, file, src, sink);
  } else if (/\.(ts|js)$/.test(file)) walkTs(file, src, sink);
}

/** Sort raw literals into the three rule kinds (design § 1). */
export function classifyLiterals(raw: Raw[], skeletons: Skeleton[], allow: ReadonlySet<string>): Inventory {
  const multi = new Map<string, string>();
  const single = new Map<string, string>();
  for (const o of raw) {
    if (o.kind === "attr" && !HUMAN_ATTRS.has(o.attr ?? "")) continue;
    const text = o.text.replace(/\s+/g, " ").trim().replace(EDGE_NON_WORD, "");
    if (allow.has(text)) continue;
    const runs = text.match(LETTER_RUN) ?? [];
    const letters = runs.reduce((n, r) => n + r.length, 0);
    const loc = `${o.file}:${o.line}`;
    if (text.includes(" ") && runs.length >= 2 && letters >= 4) {
      // Two lowercase code words in a script literal ("flex gap", "sl no") are
      // identifiers, not prose.
      if (o.kind === "lit" && /^[a-z0-9 _-]+$/.test(text) && runs.length < 3) continue;
      if (!multi.has(text)) multi.set(text, loc);
    } else if (runs.length === 1 && /^[A-Z][a-z]{2,}$/.test(text)) {
      if (!single.has(text)) single.set(text, loc);
    }
  }
  // A template whose only static words are allowlisted (`${title} · TunaTale`)
  // adds nothing but data around the brand.
  const unlisted = (p: string) => [...allow].reduce((s, a) => s.split(a).join(" "), p);
  const kept = skeletons.filter((sk) => staticLetters(sk.parts.map((p) => (p === null ? null : unlisted(p)))) >= 3);
  return {
    multi: [...multi].map(([text, loc]) => ({ text, loc })),
    single: [...single].map(([text, loc]) => ({ text, loc })),
    skeletons: kept,
  };
}

/**
 * The inventory of every source file under `root/src` (or `root` itself when
 * it has no `src`), with paths shown relative to `root`.
 */
export function buildInventory(root: string, allow: ReadonlySet<string> = new Set()): Inventory {
  const sink: Sink = { raw: [], skeletons: [] };
  let srcDir = join(root, "src");
  try {
    statSync(srcDir);
  } catch {
    srcDir = root;
  }
  for (const path of walk(srcDir)) {
    const file = relative(root, path);
    if (SKIP_FILE.test(`/${file}`)) continue;
    if (!/\.(svelte|ts|js)$/.test(file)) continue;
    scanSource(file, readFileSync(path, "utf8"), sink);
  }
  return classifyLiterals(sink.raw, sink.skeletons, allow);
}

/** `frontend/tests/ui-strings-allowlist.txt`: `<literal>\t<reason>` per line. */
export function readAllowlist(path: string): Array<{ literal: string; reason: string; line: number }> {
  const out: Array<{ literal: string; reason: string; line: number }> = [];
  readFileSync(path, "utf8")
    .split("\n")
    .forEach((raw, i) => {
      if (!raw.trim() || raw.startsWith("#")) return;
      const [literal, reason] = raw.split("\t");
      if (!reason?.trim()) throw new Error(`ui-strings-allowlist.txt:${i + 1}: needs "<literal>\\t<reason>"`);
      out.push({ literal, reason: reason.trim(), line: i + 1 });
    });
  return out;
}
