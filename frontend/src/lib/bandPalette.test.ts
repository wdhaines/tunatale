import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// The light theme's strength colours (tunatale-yh47.4): the owner's pick of 2026-12-25, dark red to
// bright green as in the dark theme. Light rises with strength, so a red-blind eye can order them.
const BANDS = ["learning", "days", "weeks", "months", "solid"];
const css = readFileSync("src/routes/+layout.svelte", "utf-8");
const light = css.slice(0, css.indexOf(":global(:root[data-theme='dark'])"));

const hexOf = (band: string) => light.match(new RegExp(`--band-${band}: (#[0-9a-f]{6});`))![1];

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = Number.parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

describe("the light strength colours", () => {
  it("are each 3:1 or more on the white card", () => {
    expect(light).toContain("--color-surface: #ffffff;");
    const low = BANDS.filter((b) => 1.05 / (luminance(hexOf(b)) + 0.05) < 3);
    expect(low).toEqual([]);
  });

  it("get lighter as a word gets stronger", () => {
    const lights = BANDS.map((b) => luminance(hexOf(b)));
    expect(lights).toEqual([...lights].sort((a, b) => a - b));
  });
});
