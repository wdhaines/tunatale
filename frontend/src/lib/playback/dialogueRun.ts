/**
 * Which dialogue plays next in a dialogues-only run (tunatale-h0q3.119; design
 * design-dialogue-runs-2026-12-21.md § 3). Pure, and on the device rather than
 * the server, so that a failed or slow list does not end a run in a car. What the
 * next lesson's page needs is kept by lessonKeep.ts (tunatale-h0q3.124).
 *
 * A round plays the learned dialogues in course order, each as often as the
 * learner's answer says, and then the first one not yet learned.
 */
import type { CurriculumDialogue } from "#lib/api.js";

export type Familiarity = CurriculumDialogue["familiarity"];
export type RunDialogue = Pick<CurriculumDialogue, "day" | "learned" | "familiarity">;

export interface RunOptions {
  /** End each round with the first dialogue not yet learned. */
  includeNew: boolean;
  /** "Play them all": every learned dialogue, whatever its answer. */
  all: boolean;
}

export interface Round {
  round: number;
  days: number[];
}

export interface RunPlace {
  round: number;
  day: number;
}

/** A dialogue the learner knows well plays in one round of this many. */
const WELL_EVERY = 3;

const newOne = (dialogues: readonly RunDialogue[]) => dialogues.find((d) => !d.learned);

function daysOf(dialogues: readonly RunDialogue[], round: number, opts: RunOptions): number[] {
  const learned = dialogues.filter((d) => d.learned);
  // By their place among the well-known ones, so that they spread over the three rounds.
  const due = learned
    .filter((d) => d.familiarity === "well")
    .filter((_, i) => i % WELL_EVERY === round % WELL_EVERY);
  const days = learned
    .filter((d) => opts.all || d.familiarity === "learning" || due.includes(d))
    .map((d) => d.day);
  const fresh = opts.includeNew ? newOne(dialogues) : undefined;
  return fresh ? [...days, fresh.day] : days;
}

/** Round *round*, or the first of the two after it that plays anything; null when none does. */
export function roundAt(
  dialogues: readonly RunDialogue[],
  round: number,
  opts: RunOptions,
): Round | null {
  for (let r = round; r < round + WELL_EVERY; r++) {
    const days = daysOf(dialogues, r, opts);
    if (days.length > 0) return { round: r, days };
  }
  return null;
}

/**
 * What plays after *place*: the next in its round, else the first of the next
 * round. A dialogue outside its round (a resting one started by hand, an answer
 * changed since) goes on at the round's next one in course order.
 */
export function nextPlace(
  dialogues: readonly RunDialogue[],
  place: RunPlace,
  opts: RunOptions,
): RunPlace | null {
  const { round, day } = place;
  const days = daysOf(dialogues, round, opts);
  const at = days.indexOf(day);
  let next: number | undefined;
  if (at >= 0) next = days[at + 1];
  else {
    const position = (x: number) => dialogues.findIndex((d) => d.day === x);
    // The new one comes after everything, wherever it stands in the course.
    const fresh = newOne(dialogues)?.day;
    next = days.find((x) => x === fresh || position(x) > position(day));
  }
  if (next !== undefined) return { round, day: next };
  const following = roundAt(dialogues, round + 1, opts);
  return following && { round: following.round, day: following.days[0] };
}

/** Where a run picks up: the dialogue it stopped on, or the next one if that no longer plays. */
export function resumePlace(
  dialogues: readonly RunDialogue[],
  stopped: { round: number; day: number | null },
  opts: RunOptions,
): RunPlace | null {
  const current = roundAt(dialogues, stopped.round, opts);
  if (!current) return null;
  const { round, days } = current;
  if (stopped.day === null) return { round, day: days[0] };
  if (days.includes(stopped.day)) return { round, day: stopped.day };
  return nextPlace(dialogues, { round: stopped.round, day: stopped.day }, opts);
}

/** A lesson title without its trailing bracket, and what the bracket says: "Taking Leave", "Wolff 1, part 2". */
export function splitTitle(title: string): { name: string; detail: string } {
  const m = /^(.*\S)\s*\(([^()]*)\)\s*$/.exec(title);
  return m ? { name: m[1], detail: m[2] } : { name: title, detail: "" };
}

/** What a line that names one dialogue calls it: without its bracket, unless another has the same name. */
export function nameOf(
  dialogues: readonly Pick<CurriculumDialogue, "day" | "title">[],
  day: number,
): string {
  const { title } = dialogues.find((d) => d.day === day)!;
  const { name } = splitTitle(title);
  return dialogues.some((d) => d.day !== day && splitTitle(d.title).name === name) ? title : name;
}
