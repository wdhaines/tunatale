/**
 * The rot guard end to end in jsdom (tunatale-xqqz.5): the sabotage drill
 * (oracle G2) and "data never fails" (G3). The drill's fixtures live outside
 * src, so it builds its own inventory from them; take() drains what the
 * render showed, so the suite-wide guard judges nothing here twice.
 */
import { render } from "@testing-library/svelte";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, inject, it } from "vitest";
import { makeClassifier } from "./classify";
import Clean from "./fixtures/Clean.svelte";
import DataShown from "./fixtures/DataShown.svelte";
import Planted from "./fixtures/Planted.svelte";
import { judge, take } from "./guard";
import { buildInventory } from "./inventory";

const FIXTURES = join(dirname(fileURLToPath(import.meta.url)), "fixtures");
const drill = makeClassifier(buildInventory(FIXTURES));

describe("sabotage drill (G2)", () => {
  it("finds each of the four planted strings and names its line", () => {
    render(Planted);
    const found = judge(drill, take()).map((f) => `${f.loc} ${f.kind} ${f.literal}`);
    expect(found.sort()).toEqual(
      [
        "Planted.svelte:8 text Bare planted text",
        "Planted.svelte:5 text planted words",
        "Planted.svelte:10 @aria-label Planted close label",
        "Planted.svelte:11 text planted suffix",
      ].sort(),
    );
  });

  it("finds nothing in the same shape when every string goes through t()", () => {
    render(Clean);
    expect(judge(drill, take())).toEqual([]);
  });
});

describe("data never fails (G3)", () => {
  it("shows a Cebuano word, an English gloss, an HTML grammar note and a translation cleanly", () => {
    render(DataShown, {
      word: "mikaon",
      gloss: "did it, or has done it",
      note: "<b>mi-</b> marks the past of a <i>volitional</i> verb: <i>mikaon</i> 'ate'",
      english: "good day",
    });
    const suite = makeClassifier(inject("uiInventory"), new Set(inject("uiAllowlist")));
    expect(judge(suite, take())).toEqual([]);
  });
});
