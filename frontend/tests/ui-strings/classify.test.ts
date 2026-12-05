/** Pins every rule of the rot guard's classifier (tunatale-xqqz.5, oracle G4). */
import { describe, expect, it } from "vitest";
import { makeClassifier } from "./classify";
import { classifyLiterals, type Inventory } from "./inventory";

const inv: Inventory = {
  multi: [
    { text: "d late", loc: "grade.ts:52" },
    { text: "Mark as Listened", loc: "ListenActions.svelte:43" },
  ],
  single: [{ text: "Understand", loc: "MasteryLine.svelte:49" }],
  skeletons: [{ parts: [null, " new · ", null, " learning · ", null, " review"], loc: "QueueStatsWidget.svelte:6" }],
};
const c = makeClassifier(inv, new Set(["TunaTale"]));
const rule = (text: string, outputs: string[] = []) => c.check(text, outputs)?.rule ?? null;

describe("classifier", () => {
  it("matches a multi-word literal anywhere, bounded by non-letters", () => {
    expect(rule("1d late")).toBe("multi");
    expect(rule("overdue: 12d late!")).toBe("multi");
    expect(rule("hold late")).toBeNull();
  });

  it("matches a capitalised word only when it stands alone", () => {
    expect(rule("Understand")).toBe("single");
    expect(rule("Understand: 40%")).toBe("single");
    expect(rule("I Understand you")).toBeNull();
  });

  it("matches a skeleton when the whole string fills it", () => {
    expect(rule("2 new · 0 learning · 5 review")).toBe("skeleton");
    expect(rule("2 new · 0 learning")).toBeNull();
  });

  it("removes t() outputs on letter boundaries only", () => {
    // The message "Listen" must not eat the front of "Listened".
    expect(rule("Mark as Listened", ["Listen"])).toBe("multi");
    expect(rule("Mark as Listened", ["Mark as Listened"])).toBeNull();
    expect(rule("Understand", ["Understand"])).toBeNull();
  });

  it("names the literal's source line and the text shown", () => {
    expect(c.check("3d late", [])).toEqual({ rule: "multi", literal: "d late", loc: "grade.ts:52", text: "3d late" });
  });

  it("lets the allowlisted brand stand alone", () => {
    expect(rule("· TunaTale")).toBeNull();
  });

  it("ignores strings with no letters left", () => {
    expect(rule("42 · 7")).toBeNull();
  });
});

describe("literal inventory rules", () => {
  const sort = (raw: Parameters<typeof classifyLiterals>[0]) => classifyLiterals(raw, [], new Set(["TunaTale"]));
  const lit = (text: string, kind: "lit" | "text" | "attr" = "lit", attr?: string) => ({ file: "F.ts", kind, attr, text, line: 1 });

  it("never takes a hyphenated id or two lowercase code words for prose", () => {
    const out = sort([lit("read-tabs"), lit("flex gap"), lit("seg-new")]);
    expect(out.multi).toEqual([]);
    expect(out.single).toEqual([]);
  });

  it("keeps lowercase prose of three words or more, and any template text", () => {
    const out = sort([lit("listen again to add more"), lit("ready to check", "text")]);
    expect(out.multi.map((m) => m.text)).toEqual(["listen again to add more", "ready to check"]);
  });

  it("reads human-facing attributes only", () => {
    const out = sort([lit("Close the dialog", "attr", "aria-label"), lit("btn btn-primary wide", "attr", "class")]);
    expect(out.multi.map((m) => m.text)).toEqual(["Close the dialog"]);
  });

  it("drops the allowlisted brand and a skeleton whose only words are the brand", () => {
    const out = classifyLiterals([lit("TunaTale")], [{ parts: [null, " · TunaTale"], loc: "x:1" }], new Set(["TunaTale"]));
    expect(out).toEqual({ multi: [], single: [], skeletons: [] });
  });
});
