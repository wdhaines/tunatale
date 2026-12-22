import { api, type CurriculumDialogue } from "#lib/api.js";
import { mediaTrace } from "#lib/mediaTrace.js";
import {
  nextPlace,
  resumePlace,
  roundAt,
  type Familiarity,
  type Round,
  type RunOptions,
  type RunPlace,
} from "#lib/playback/dialogueRun.js";
import { createLocalPref } from "./localPref.svelte";

// A dialogues-only run, per course and per device (tunatale-h0q3.119, .120): the
// round and dialogue it stopped on, and the last list of dialogues the server
// sent. All of it is on the device so that the next dialogue is found when the
// server does not answer. Its page still needs the network: the device does not
// keep it yet (tunatale-h0q3.124). The rules are playback/dialogueRun.ts.

export interface DialogueRun {
  /** The run is on: true from its ▶ until another lesson, or the course page, is opened. */
  active: boolean;
  round: number;
  /** The dialogue it is on or stopped on; null before the first start. */
  day: number | null;
  includeNew: boolean;
  /** Started with "Play them all": answers are not asked. */
  all: boolean;
  dialogues: CurriculumDialogue[];
}

const NEW_RUN: DialogueRun = {
  active: false,
  round: 0,
  day: null,
  includeNew: true,
  all: false,
  dialogues: [],
};

type Runs = Record<string, DialogueRun>;

function isRun(x: unknown): x is DialogueRun {
  if (x === null || typeof x !== "object") return false;
  const run = x as Record<string, unknown>;
  return (
    typeof run.active === "boolean" &&
    typeof run.round === "number" &&
    (run.day === null || typeof run.day === "number") &&
    typeof run.includeNew === "boolean" &&
    typeof run.all === "boolean" &&
    Array.isArray(run.dialogues)
  );
}

/** The stored map, trusting only well-formed runs: garbage reads as never started. */
function parseRuns(raw: string | null): Runs {
  try {
    const data = Object.entries(JSON.parse(raw ?? "{}") as object);
    return Object.fromEntries(data.filter((e): e is [string, DialogueRun] => isRun(e[1])));
  } catch {
    return {};
  }
}

const pref = createLocalPref<Runs>("dialogueRuns", { parse: parseRuns, serialize: JSON.stringify });

const get = (course: string): DialogueRun => pref.value[course] ?? NEW_RUN;
const patch = (course: string, change: Partial<DialogueRun>) =>
  pref.set({ ...pref.value, [course]: { ...get(course), ...change } });

function options(run: DialogueRun, all = run.all): RunOptions {
  // Before anything is learned the new one is all there is, so its switch cannot leave it out.
  return { includeNew: run.includeNew || !run.dialogues.some((d) => d.learned), all };
}

/** How long a hand-off waits for a fresh list before it goes by the stored one: a weak signal must not end a drive. */
export const REFRESH_MS = 5000;

export const dialogueRun = {
  get,

  /** Ask the server for the course's dialogues. Throws, leaving the stored list, when it cannot. */
  async load(course: string): Promise<void> {
    patch(course, { dialogues: await api.getCurriculumDialogues(course) });
  },

  setIncludeNew(course: string, includeNew: boolean): void {
    patch(course, { includeNew });
  },

  /**
   * Change an answer here at once and then on the server; false, with the old one back, when that
   * fails. The Grade page asks about a dialogue this device may have no list of: then only the server changes.
   */
  async answer(course: string, day: number, familiarity: Familiarity): Promise<boolean> {
    const put = (f: Familiarity) =>
      patch(course, {
        dialogues: get(course).dialogues.map((d) => (d.day === day ? { ...d, familiarity: f } : d)),
      });
    const stored = () => get(course).dialogues.find((d) => d.day === day)?.familiarity;
    const before = stored();
    put(familiarity);
    try {
      await api.setDialogueFamiliarity(course, day, familiarity);
      return true;
    } catch {
      // Unless a later tap has changed it since.
      if (before !== undefined && stored() === familiarity) put(before);
      return false;
    }
  },

  /** Where ▶ starts: the dialogue a run stopped on, or the next that still plays. Null: all rest. */
  resume(course: string, all = false): RunPlace | null {
    const run = get(course);
    return resumePlace(run.dialogues, run, options(run, all));
  },

  round(course: string, round: number, all?: boolean): Round | null {
    const run = get(course);
    return roundAt(run.dialogues, round, options(run, all));
  },

  start(course: string, place: RunPlace, all = false): void {
    patch(course, { ...place, all, active: true });
  },

  /** End any run, keeping its place. */
  stop(): void {
    if (!Object.values(pref.value).some((run) => run.active)) return;
    pref.set(
      Object.fromEntries(Object.entries(pref.value).map(([k, v]) => [k, { ...v, active: false }])),
    );
  },

  /** A lesson was opened: its place in the run, if the run is what opened it. Any other lesson ends the run. */
  arrive(course: string, day: number): RunPlace | null {
    const run = get(course);
    if (run.active && run.day === day) return { round: run.round, day };
    this.stop();
    return null;
  },

  /** What plays after *place*, by the list as it is here. */
  next(course: string, place: RunPlace): RunPlace | null {
    const run = get(course);
    return nextPlace(run.dialogues, place, options(run));
  },

  /** Before a hand-off: ask for a fresh list, and go by the stored one when none comes in time. */
  async refresh(course: string): Promise<void> {
    let timer!: ReturnType<typeof setTimeout>;
    const late = new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error("no answer in time")), REFRESH_MS);
    });
    try {
      const dialogues = await Promise.race([api.getCurriculumDialogues(course), late]);
      patch(course, { dialogues });
    } catch (err) {
      mediaTrace(`handoff:dialogues-failed err=${String(err)}`);
    } finally {
      clearTimeout(timer);
    }
  },

  /** The run moves on from *place*: the dialogue it goes to, or null when nothing is left to play. */
  advance(
    course: string,
    place: RunPlace,
  ): { place: RunPlace; dialogue: CurriculumDialogue } | null {
    const next = this.next(course, place);
    if (!next) return null;
    patch(course, next);
    return { place: next, dialogue: get(course).dialogues.find((d) => d.day === next.day)! };
  },

  /** Re-read storage, as a fresh page load would. For tests. */
  reset(): void {
    pref.init();
  },
};
