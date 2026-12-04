// tunatale-h0q3.81 oracles 3 and 5: TT's renderer draws every fixture card as Anki's own engine did,
// and refuses template syntax it does not know.
import { describe, expect, it } from "vitest";
import notetype from "./notetype.json";
import fixture from "./anki-render.fixture.json";
import { renderCard } from "./render.js";

/** Parsed DOM, serialised: attribute escaping (`&#x20;` vs ` `) washes out, structure and text do not. */
function dom(html: string): string {
  const div = document.createElement("div");
  div.innerHTML = html;
  return div.innerHTML;
}

/** Anki leaves `[anki:play:q:N]` where the template had the side's Nth `[sound:]`. */
function withSounds(html: string, side: "q" | "a", files: string[]): string {
  return html.replace(
    new RegExp(`\\[anki:play:${side}:(\\d+)\\]`, "g"),
    (_, i) => `[sound:${files[Number(i)]}]`,
  );
}

describe("the TT Sentence template, rendered as Anki renders it", () => {
  it("was rendered from the template TT draws", () => {
    expect(fixture.sha256).toBe(notetype.sha256);
    expect(fixture.cases.length).toBeGreaterThanOrEqual(13);
  });

  for (const c of fixture.cases) {
    it(`${c.name}: front`, () => {
      const tt = renderCard(notetype.qfmt, c.fields, c.ord, "front");
      expect(dom(tt)).toBe(dom(withSounds(c.front, "q", c.front_av)));
    });
    it(`${c.name}: back`, () => {
      const tt = renderCard(notetype.afmt, c.fields, c.ord, "back");
      expect(dom(tt)).toBe(dom(withSounds(c.back, "a", c.back_av)));
    });
  }

  it("a fixture case is not trivially equal: the front and the back differ, and a wrong ord changes the card", () => {
    const c = fixture.cases.find((x) => x.name === "one-word-blank")!;
    const front = dom(renderCard(notetype.qfmt, c.fields, c.ord, "front"));
    expect(front).not.toBe(dom(renderCard(notetype.afmt, c.fields, c.ord, "back")));
    expect(front).not.toBe(dom(renderCard(notetype.qfmt, c.fields, c.ord + 1, "front")));
  });
});

describe("syntax the renderer does not know fails loudly", () => {
  const fields = { Text: "{{c1::Ja}}", English: "" };

  it.each([
    ["{{type:Text}}", "does not support: {{type:Text}}"],
    ["{{text:English}}", "does not support"],
    ["{{FrontSide}}", "does not support: {{FrontSide}}"],
    ["{{#English}}x", "unclosed template section {{#English}}"],
    ["x{{/English}}", "unbalanced template tag {{/English}}"],
    ["{{#Text}}x{{/English}}", "unbalanced template tag {{/English}}"],
    ["{{Missing}}", "the note has no field Missing"],
  ])("%s", (template, message) => {
    expect(() => renderCard(template, fields, 0, "front")).toThrow(message);
  });

  it("a cloze hint", () => {
    expect(() => renderCard("{{cloze:Text}}", { Text: "{{c1::Ja::yes}}" }, 0, "front")).toThrow(
      "cloze hints",
    );
  });

  it("an unclosed cloze", () => {
    expect(() => renderCard("{{cloze:Text}}", { Text: "{{c1::Ja" }, 0, "front")).toThrow(
      "unclosed cloze",
    );
  });
});

describe("the parts the fixture does not reach", () => {
  it("a stray }} in a cloze field is text", () => {
    expect(renderCard("{{cloze:Text}}", { Text: "a }} b" }, 0, "back")).toBe("a }} b");
  });

  it("an empty field by Anki's test: whitespace, <br> and <div> only", () => {
    const t = "{{#F}}shown{{/F}}{{^F}}hidden{{/F}}";
    expect(renderCard(t, { F: " <br> <div></div>\n" }, 0, "front")).toBe("hidden");
    expect(renderCard(t, { F: "<b></b>" }, 0, "front")).toBe("shown");
  });
});
