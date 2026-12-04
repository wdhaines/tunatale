// tunatale-h0q3.81: the notetype's CSS stays inside TT's card body, in TT's colours.
import { describe, expect, it } from "vitest";
import notetype from "./notetype.json";
import { NOTE_CSS, ROOT, scopeCss } from "./style.js";

describe("scopeCss", () => {
  it("prefixes every selector of every rule, keeping the bodies", () => {
    expect(scopeCss(".a, .b:has(.c) { x: 1; }\n.d { y: 2; }", "r")).toBe(
      ".r .a, .r .b:has(.c) { x: 1; }\n.r .d { y: 2; }",
    );
  });

  it("refuses an at-rule rather than scope it wrong", () => {
    expect(() => scopeCss("@media (x) { .a { y: 1; } }")).toThrow("at-rules");
  });

  it("the notetype's CSS: every rule lands inside the card body, and Anki's page rules match nothing in TT", () => {
    const scoped = scopeCss(notetype.css);
    const selectors = scoped
      .split("}")
      .filter((r) => r.trim())
      .flatMap((rule) => rule.split("{")[0].split(","));
    expect(selectors.length).toBeGreaterThan(40);
    for (const s of selectors) expect(s.trim().startsWith(`.${ROOT} `)).toBe(true);
    expect(scoped).toContain(`.${ROOT} .card {`); // .card is Anki's page, never inside TT's body
  });

  it("TT's theme follows, so its variables win", () => {
    expect(NOTE_CSS.indexOf("--ink: var(--color-text)")).toBeGreaterThan(
      NOTE_CSS.indexOf("--ink: #1C1F23"),
    );
    expect(NOTE_CSS).toContain(
      `:root[data-theme='dark'] .${ROOT} .tt-lineart { filter: invert(.88); }`,
    );
  });
});
