/**
 * The UI rot guard's DOM half (tunatale-xqqz.5, design § 2 "Dynamic check").
 *
 * Between `start()` and `stop()` it records every t() output and every visible
 * string the document gains: each text node, plus the attributes a reader sees
 * or a screen reader speaks. Strings are recorded when the mutation arrives,
 * so testing-library's cleanup (which empties the body) cannot hide them; the
 * verdict comes at the end, against every t() output of the test.
 *
 * jsdom has no `checkVisibility`, so everything outside script/style/template
 * counts as visible.
 */
import { setTranslateObserver } from "../../src/lib/i18n/i18n.svelte";
import type { Classifier, Finding } from "./classify";

export const GUARD_ATTRS = ["title", "aria-label", "placeholder", "alt"] as const;

export type Seen = { kind: "text" | `@${(typeof GUARD_ATTRS)[number]}`; text: string };

let observer: MutationObserver | null = null;
let seen = new Map<string, Seen>();
let outputs = new Set<string>();

function record(kind: Seen["kind"], text: string): void {
  if (!/\p{L}/u.test(text)) return;
  const norm = text.replace(/\s+/g, " ").trim();
  seen.set(`${kind}\u0000${norm}`, { kind, text: norm });
}

function scan(el: Element): void {
  if (el.closest("script,style,noscript,template")) return;
  for (const n of el.childNodes) if (n.nodeType === 3) record("text", (n as Text).data);
  for (const a of GUARD_ATTRS) {
    const v = el.getAttribute(a);
    if (v) record(`@${a}`, v);
  }
}

function handle(records: MutationRecord[]): void {
  for (const m of records) {
    if (m.type === "childList") {
      for (const n of m.addedNodes) {
        if (n.nodeType === 3) {
          if (n.parentElement) scan(n.parentElement);
        } else if (n.nodeType === 1) {
          scan(n as Element);
          (n as Element).querySelectorAll("*").forEach(scan);
        }
      }
    } else if (m.type === "characterData") {
      const p = (m.target as Text).parentElement;
      if (p) scan(p);
    } else scan(m.target as Element);
  }
}

/** Begin a test: forget the last one, observe the document and t(). */
export function start(): void {
  seen = new Map();
  outputs = new Set();
  setTranslateObserver((_key, out) => outputs.add(out));
  observer = new MutationObserver(handle);
  observer.observe(document, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
    attributeFilter: [...GUARD_ATTRS],
  });
  // Anything already in the document (a test that rendered in a beforeAll).
  if (document.body) {
    scan(document.body);
    document.body.querySelectorAll("*").forEach(scan);
  }
}

/** Hand over what the test showed and what t() returned, and clear both. */
export function take(): { seen: Seen[]; outputs: string[] } {
  if (observer) handle(observer.takeRecords());
  const out = { seen: [...seen.values()], outputs: [...outputs] };
  seen = new Map();
  outputs = new Set();
  return out;
}

/** End a test: stop observing. */
export function stop(): void {
  observer?.disconnect();
  observer = null;
  setTranslateObserver(null);
}

export function judge(classifier: Classifier, taken: ReturnType<typeof take>): Array<Finding & { kind: string }> {
  const findings: Array<Finding & { kind: string }> = [];
  for (const s of taken.seen) {
    const f = classifier.check(s.text, taken.outputs);
    if (f) findings.push({ ...f, kind: s.kind });
  }
  return findings;
}

export function formatFindings(testName: string, findings: Array<Finding & { kind: string }>): string {
  const lines = findings.map(
    (f) => `  ${f.loc}  ${JSON.stringify(f.literal)} (${f.rule}) shown as ${f.kind} ${JSON.stringify(f.text)}`,
  );
  return (
    `UI rot guard (tunatale-xqqz.5): "${testName}" shows ${findings.length} string(s) not from t():\n` +
    `${lines.join("\n")}\n` +
    "Move each into src/lib/i18n/en.ts and render it with t(). Only the brand may be allowlisted " +
    "(tests/ui-strings-allowlist.txt)."
  );
}
