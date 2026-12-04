/**
 * The notetype's CSS, scoped to TT's card body and coloured by TT's theme (tunatale-h0q3.81).
 *
 * Every rule of the notetype's CSS is prefixed with the wrapper's class, so its
 * `.card` and `.nightMode` rules (Anki's page) never match inside TT, and nothing
 * leaks onto the rest of the Review page. The notetype's colour variables are then
 * mapped onto TT's tokens, the map the owner approved in the mockup
 * (https://claude.ai/artifact/QLVykNCUtPxWZyrbnYBedX). Line art inverts under TT's
 * dark theme, the way `.nightMode .tt-lineart` does in Anki.
 */
import notetype from "./notetype.json";

export const ROOT = "tt-note";

/** *css* with every selector prefixed by `.<root> `. Refuses at-rules: the notetype has none today. */
export function scopeCss(css: string, root: string = ROOT): string {
  if (css.includes("@"))
    throw new Error("at-rules in the notetype CSS: scopeCss does not handle them");
  return css
    .split("}")
    .filter((rule) => rule.trim())
    .map((rule) => {
      const [selectors, body] = rule.split("{");
      const scoped = selectors
        .split(",")
        .map((s) => `.${root} ${s.trim()}`)
        .join(", ");
      return `${scoped} {${body}}`;
    })
    .join("\n");
}

const THEME = `
.${ROOT} .tt-card {
 --ink: var(--color-text); --muted: var(--color-muted); --them: var(--color-surface-2);
 --them-ink: var(--color-text); --you: color-mix(in srgb, var(--color-info) 22%, var(--color-surface));
 --accent: var(--color-info); --warm: var(--color-accent); --warm-bg: var(--color-highlight);
 --rule: var(--color-border); --pic: var(--color-surface-2); padding: 4px 0 8px; font-family: inherit;
}
:root:not([data-theme='dark']) .${ROOT} .tt-card { --warm: #8a4f00; } /* 4.68:1 on the --you bubble; the mock's #9a5a00 read 3.91 */
.${ROOT} .tt-fold summary { color: var(--color-text); }
:root[data-theme='dark'] .${ROOT} .tt-lineart { filter: invert(.88); }
.${ROOT} .replay-button {
 width: 36px; height: 36px; border-radius: 50%; border: 1px solid var(--color-text);
 background: var(--color-text); color: var(--color-bg); font-size: 14px; cursor: pointer; padding: 0;
}
`;

/** The style sheet the Review card's note body loads. */
export const NOTE_CSS = scopeCss(notetype.css) + THEME;
