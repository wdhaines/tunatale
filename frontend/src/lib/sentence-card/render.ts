/**
 * The "TT Sentence" notetype's template, rendered the way Anki renders it (tunatale-h0q3.81).
 *
 * TT draws sentence, drill and exercise cards from the note's fields and the
 * notetype's own template (`notetype.json`, copied from
 * `backend/app/cards/sentence_notetype.py`), so it draws what Anki draws. This
 * renderer knows only the syntax that template uses:
 *
 * - `{{Field}}` (the field's HTML, raw, as Anki inserts it),
 * - `{{#Field}}…{{/Field}}` and `{{^Field}}…{{/Field}}` (Anki's emptiness test),
 * - `{{cloze:Text}}` (Anki's cloze markup for the card's number),
 * - `[sound:file]`, left in the output for the caller to turn into a play button.
 *
 * Anything else in `{{…}}` throws, so a later template edit that needs more fails
 * the parity test instead of rendering wrong. `render.test.ts` compares every
 * case of `anki-render.fixture.json`, rendered by Anki's own engine.
 */

export type Side = "front" | "back";

type Node =
  | { kind: "text"; text: string }
  | { kind: "field"; name: string }
  | { kind: "cloze"; name: string }
  | { kind: "section"; name: string; inverted: boolean; children: Node[] };

const TAG = /\{\{(.*?)\}\}/gs;

function parse(template: string): Node[] {
  const root: Node[] = [];
  const stack: { name: string; children: Node[] }[] = [{ name: "", children: root }];
  let last = 0;
  for (const m of template.matchAll(TAG)) {
    const top = stack[stack.length - 1];
    if (m.index > last) top.children.push({ kind: "text", text: template.slice(last, m.index) });
    last = m.index + m[0].length;
    const tag = m[1].trim();
    if (tag.startsWith("#") || tag.startsWith("^")) {
      const node: Node = {
        kind: "section",
        name: tag.slice(1),
        inverted: tag[0] === "^",
        children: [],
      };
      top.children.push(node);
      stack.push({ name: node.name, children: node.children });
    } else if (tag.startsWith("/")) {
      if (stack.length === 1 || top.name !== tag.slice(1))
        throw new Error(`unbalanced template tag {{${tag}}}`);
      stack.pop();
    } else if (tag.startsWith("cloze:")) {
      top.children.push({ kind: "cloze", name: tag.slice("cloze:".length) });
    } else if (/^[\w ]+$/.test(tag) && tag !== "FrontSide") {
      top.children.push({ kind: "field", name: tag });
    } else {
      throw new Error(`template syntax this renderer does not support: {{${tag}}}`);
    }
  }
  if (stack.length !== 1)
    throw new Error(`unclosed template section {{#${stack[stack.length - 1].name}}}`);
  if (last < template.length) root.push({ kind: "text", text: template.slice(last) });
  return root;
}

/** Anki's `field_is_empty`: nothing but whitespace, `<br>` and `<div>` tags. */
const EMPTY = /^(?:\s|<\/?(?:br|div) ?\/?>)*$/i;

function field(fields: Record<string, string>, name: string): string {
  if (!(name in fields)) throw new Error(`the note has no field ${name}`);
  return fields[name];
}

function escapeAttr(s: string): string {
  return s
    .replaceAll("&", "&amp;")
    .replaceAll('"', "&quot;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

type Cloze = { kind: "text"; text: string } | { kind: "cloze"; n: number; children: Cloze[] };

/** `{{cN::…}}`, nested, as a tree. A hint (`{{cN::text::hint}}`) is syntax this renderer does not support. */
function parseCloze(text: string): Cloze[] {
  const root: Cloze[] = [];
  const stack: Cloze[][] = [root];
  const token = /\{\{c(\d+)::|\}\}/g;
  let last = 0;
  for (const m of text.matchAll(token)) {
    const top = stack[stack.length - 1];
    if (m.index > last) top.push({ kind: "text", text: text.slice(last, m.index) });
    last = m.index + m[0].length;
    if (m[0] === "}}") {
      if (stack.length === 1) {
        top.push({ kind: "text", text: "}}" });
        continue;
      }
      stack.pop();
    } else {
      const node: Cloze = { kind: "cloze", n: Number(m[1]), children: [] };
      top.push(node);
      stack.push(node.children);
    }
  }
  if (last < text.length) stack[stack.length - 1].push({ kind: "text", text: text.slice(last) });
  if (stack.length !== 1) throw new Error(`unclosed cloze in ${text}`);
  const hint = (nodes: Cloze[]): boolean =>
    nodes.some((c) => (c.kind === "text" ? c.text.includes("::") : hint(c.children)));
  if (hint(root)) throw new Error(`cloze hints are syntax this renderer does not support: ${text}`);
  return root;
}

/** The answer an active cloze reveals: its text, inner clozes shown inactive (what Anki puts in `data-cloze`). */
function revealed(nodes: Cloze[], n: number, side: Side): string {
  return nodes.map((c) => clozeNode(c, n, side, true)).join("");
}

function clozeNode(c: Cloze, n: number, side: Side, inside: boolean): string {
  if (c.kind === "text") return c.text;
  if (c.n !== n || inside) {
    return `<span class="cloze-inactive" data-ordinal="${c.n}">${revealed(c.children, n, side)}</span>`;
  }
  if (side === "back")
    return `<span class="cloze" data-ordinal="${n}">${revealed(c.children, n, side)}</span>`;
  return `<span class="cloze" data-cloze="${escapeAttr(revealed(c.children, n, side))}" data-ordinal="${n}">[...]</span>`;
}

function renderCloze(text: string, n: number, side: Side): string {
  const walk = (nodes: Cloze[]): string =>
    nodes
      .map((c) => {
        if (c.kind === "text") return c.text;
        if (c.n === n) return clozeNode(c, n, side, false);
        return `<span class="cloze-inactive" data-ordinal="${c.n}">${walk(c.children)}</span>`;
      })
      .join("");
  return walk(parseCloze(text));
}

function renderNodes(nodes: Node[], fields: Record<string, string>, n: number, side: Side): string {
  return nodes
    .map((node) => {
      switch (node.kind) {
        case "text":
          return node.text;
        case "field":
          return field(fields, node.name);
        case "cloze":
          return renderCloze(field(fields, node.name), n, side);
        case "section": {
          const shown = !EMPTY.test(field(fields, node.name));
          return shown !== node.inverted ? renderNodes(node.children, fields, n, side) : "";
        }
      }
    })
    .join("");
}

/**
 * The card's HTML for *side*: *template* (`qfmt` for the front, `afmt` for the back)
 * over the note's *fields*, for the card whose ord is *ord* (cloze number ord + 1).
 */
export function renderCard(
  template: string,
  fields: Record<string, string>,
  ord: number,
  side: Side,
): string {
  return renderNodes(parse(template), fields, ord + 1, side);
}
