// The line Listen shows under the player naming what is playing
// (tunatale-cs3p slice 4): "Drill 1 of 2 · Nia siya dinhi." inside a lesson's
// own drills, the section's title everywhere else.
//
// A Wolff practice lesson keeps ALL its drills in ONE affix_drill section, so
// the drill number is not a section index. It is read from the cues already
// rendered, with no new field and no re-render, because the story-drill
// builder (section_builder.py::build_story_drill_section) emits a fixed shape:
// the narrator's title, then for each drill exactly one narrator instruction,
// that instruction's English or a hint (roles of their own), an optional model,
// and cue/answer pairs. A drill that does its first steps for the learner
// (tunatale-h0q3.109) says them as shown_cue/shown_answer pairs inside an
// opening, between English lines of the opening role. Its prompts are in the lesson's
// language. A rule-built affix drill (build_affix_drill_section) speaks its
// prompts in the narrator's English and has many narrator lines, so it is
// told apart by its prompts and keeps the plain title. Measured on all 24
// live drill sections 2026-11-23: 3 rule-built, 21 story (1-3 drills each).
//
// storyDrills is that boundary rule on its own. Read's drill tabs (slice 3)
// seek to a drill's opener with it, so a tab and this line can never disagree
// about where a drill starts (the owner, 2026-11-23: cue ranges, no re-render).

import type { Cue } from "#lib/api.js";
import { t } from "#lib/i18n/i18n.svelte.js";
import { recordSwitched } from "#lib/i18n/labelReveal.js";

/**
 * The words a screen prints for a cue: its written spelling where it has one, else what is said.
 * An instruction said in the lesson's language is a switched label (tunatale-h0q3.16): printing it
 * records its English, as t() does, so a long-press shows it.
 */
export function shownText(cue: Cue | null): string {
  if (cue?.english) recordSwitched(cue.text, cue.english);
  return cue?.written ?? cue?.text ?? "";
}

// tunatale-h0q3.104 (owner 12-14, option B): on a take-a-role track a caption
// says what kind of cue it is. A speaker's name ("name") and your character's
// name cueing your line ("your_turn") read "Inting:"; the narrator's "Next" and
// scene notes are directions. Spoken lines, the English prompt included, stay
// plain, as does every cue off a take-a-role track.
export type CaptionKind = "name" | "your-turn" | "direction";
const CAPTION_KINDS: Record<string, CaptionKind> = {
  name: "name",
  your_turn: "your-turn",
  next: "direction",
  narrator: "direction",
  instruction_english: "direction",
  instruction_note: "direction",
};

/** What kind of take-a-role cue a caption shows, or null for a spoken line. */
export function captionKind(cue: Cue | null): CaptionKind | null {
  if (cue?.section_type !== "take_role") return null;
  return CAPTION_KINDS[cue.role] ?? null;
}

/** The words the caption prints: a speaker's name ends with a colon. */
export function captionText(cue: Cue | null): string {
  const kind = captionKind(cue);
  const text = shownText(cue);
  return kind === "name" || kind === "your-turn" ? `${text}:` : text;
}

/** One step of a story drill: the cue you hear, and the sentence you say. */
export interface StoryDrillStep {
  prompt: Cue;
  /** null when the render stopped before it (never seen live; kept rather than dropped). */
  answer: Cue | null;
}

/** One drill inside a story drill section, as its cues lay it out. */
export interface StoryDrill {
  /** The narrator's instruction the drill opens on, as said: where a tab seeks to. */
  opener: Cue;
  /** The grammar hint after it, always English; "" for a drill with none. */
  note: string;
  /** A substitution drill's model sentence; a transformation or a question has none. */
  model: Cue | null;
  /** What names the drill: its model sentence, else its instruction. */
  label: string;
  /** The first steps, done for the learner before their turn (tunatale-h0q3.109); none on most drills. */
  examples: StoryDrillStep[];
  /** The last example's answer said again after "Now you.": the sentence the first cue changes (tunatale-3rhp). */
  start: Cue | null;
  /** The steps the learner says. */
  steps: StoryDrillStep[];
}

// What may follow a drill's one narrator instruction, always in English
// (tunatale-h0q3.16): its translation, the once it is said in both languages,
// the drill's grammar hint, and the English of an opening that shows the first
// steps (its model's English, "Listen.", "Next", "Now you.", tunatale-h0q3.109).
const FOLLOWS_INSTRUCTION = new Set(["instruction_english", "instruction_note", "opening"]);

/**
 * The drills in ONE section's cues, in order, or null when the section is not a
 * story drill (another section type, a rule-built affix drill, or no cues).
 */
export function storyDrills(section: Cue[]): StoryDrill[] | null {
  if (section.length === 0 || section[0].section_type !== "affix_drill") return null;
  const narratorLanguage = section[0].language_code;
  const isStory = section.some((c) => c.role === "prompt" && c.language_code !== narratorLanguage);
  if (!isStory) return null;

  const openers = section.flatMap((c, i) => (c.role === "narrator" && i > 0 ? [i] : []));
  return openers.map((at, k) => {
    const end = k + 1 < openers.length ? openers[k + 1] : section.length;
    const all = section.slice(at + 1, end);
    const body = all.filter((c) => !FOLLOWS_INSTRUCTION.has(c.role));
    const model = body[0]?.role === "model" ? body[0] : null;
    const pairs = (cueRole: string, answerRole: string): StoryDrillStep[] =>
      body.flatMap((c, i) =>
        c.role === cueRole
          ? [{ prompt: c, answer: body[i + 1]?.role === answerRole ? body[i + 1] : null }]
          : [],
      );
    return {
      opener: section[at],
      note: all.find((c) => c.role === "instruction_note")?.text ?? "",
      model,
      label: shownText(model ?? section[at]),
      examples: pairs("shown_cue", "shown_answer"),
      start: body.find((c) => c.role === "start_sentence") ?? null,
      steps: pairs("prompt", "answer"),
    };
  });
}

/** The line in two halves: what plays ("Drill 1 of 2", or the section title) and what
 * names the drill. `sentence` is true when that name is the drill's model sentence, which
 * gives the drill away, so Listen blurs it with the captions (the owner, 2026-12-04). */
export interface SectionLineParts {
  head: string;
  label: string;
  sentence: boolean;
}

export function sectionLineParts(
  cues: Cue[] | null,
  current: Cue | null,
  sectionTitle: string,
): SectionLineParts | null {
  if (current === null) return null;
  const titleOnly = { head: sectionTitle, label: "", sentence: false };
  const section = (cues ?? []).filter((c) => c.section_index === current.section_index);
  const at = section.findIndex((c) => c.index === current.index);
  if (at < 0) return titleOnly;
  const drills = storyDrills(section);
  if (drills === null) return titleOnly;

  const k = drills.filter((d) => section.indexOf(d.opener) <= at).length;
  if (k === 0) return titleOnly;
  const drill = drills[k - 1];
  return {
    head: t("lessonPlayer.sectionLine.drill", { n: k, total: drills.length }),
    label: drill.label,
    sentence: drill.model !== null,
  };
}
