/**
 * The rounds of a dialogues-only run (tunatale-h0q3.119): the oracle table of
 * design-dialogue-runs-2026-12-21.md § 4, as literals.
 */
import { describe, it, expect } from "vitest";
import {
  nextPlace,
  resumePlace,
  roundAt,
  type RunDialogue,
  type RunOptions,
} from "../dialogueRun.js";

const COURSE = [1, 2, 13, 3, 4, 14, 17, 19, 25, 26, 34];
const FIVE = [1, 2, 13, 3, 4];

/** The course with these days learned, known well, by heart, or without audio. */
function course(s: {
  learned?: number[];
  well?: number[];
  heart?: number[];
  silent?: number[];
}): RunDialogue[] {
  return COURSE.filter((day) => !s.silent?.includes(day)).map((day) => ({
    day,
    learned: s.learned?.includes(day) ?? false,
    familiarity: s.heart?.includes(day) ? "by_heart" : s.well?.includes(day) ? "well" : "learning",
  }));
}
const opts = (o: Partial<RunOptions> = {}): RunOptions => ({ includeNew: true, all: false, ...o });
const OFF = opts({ includeNew: false });

const R1 = course({ learned: FIVE });
const R2 = course({ learned: FIVE, heart: [1], well: [2] });
const R4 = course({});
const R5 = course({ learned: FIVE, heart: FIVE });
const R6 = course({ learned: COURSE, heart: COURSE });
const R8 = course({ learned: FIVE, well: [1], heart: [2, 13, 3, 4] });

type Rounds = [number, number[]] | null;
const same = (days: number[]): Rounds[] => [0, 1, 2, 3].map((r) => [r, days]);

describe("rounds", () => {
  const rows: [string, RunDialogue[], RunOptions, Rounds[]][] = [
    ["R1 nothing answered", R1, opts(), same([1, 2, 13, 3, 4, 14])],
    [
      "R2 one by heart, one known well",
      R2,
      opts(),
      [
        [0, [2, 13, 3, 4, 14]],
        [1, [13, 3, 4, 14]],
        [2, [13, 3, 4, 14]],
        [3, [2, 13, 3, 4, 14]],
      ],
    ],
    [
      "R2b the same, new one off",
      R2,
      OFF,
      [
        [0, [2, 13, 3, 4]],
        [1, [13, 3, 4]],
        [2, [13, 3, 4]],
        [3, [2, 13, 3, 4]],
      ],
    ],
    [
      "R3 the new one learned",
      course({ learned: [...FIVE, 14] }),
      opts(),
      same([1, 2, 13, 3, 4, 14, 17]),
    ],
    ["R4 none learned", R4, opts(), same([1])],
    ["R5 all by heart", R5, opts(), same([14])],
    ["R5b the same, new one off", R5, OFF, [null, null, null, null]],
    ["R6 the whole course by heart", R6, opts(), [null, null, null, null]],
    ["R6b the same, play them all", R6, opts({ all: true }), same(COURSE)],
    [
      "R7 five known well, new one off",
      course({ learned: FIVE, well: FIVE }),
      OFF,
      [
        [0, [1, 3]],
        [1, [2, 4]],
        [2, [13]],
        [3, [1, 3]],
      ],
    ],
    [
      "R8 one known well, the rest by heart, new one off",
      R8,
      OFF,
      [
        [0, [1]],
        [3, [1]],
        [3, [1]],
        [3, [1]],
      ],
    ],
    [
      "R9 one studied ahead",
      course({ learned: [...FIVE, 17] }),
      opts(),
      same([1, 2, 13, 3, 4, 17, 14]),
    ],
    [
      "R10 one without audio",
      course({ learned: FIVE, silent: [2] }),
      opts(),
      same([1, 13, 3, 4, 14]),
    ],
  ];
  it.each(rows)("%s", (_name, dialogues, options, expected) => {
    const got = [0, 1, 2, 3].map((r) => roundAt(dialogues, r, options));
    expect(got).toEqual(expected.map((e) => e && { round: e[0], days: e[1] }));
  });

  it("the new one's stored answer is ignored until it is learned", () => {
    expect(roundAt(course({ learned: FIVE, heart: [14] }), 0, opts())?.days).toEqual([
      1, 2, 13, 3, 4, 14,
    ]);
  });
});

describe("next", () => {
  const rows: [string, RunDialogue[], RunOptions, [number, number], [number, number] | null][] = [
    ["N1 within a round", R1, opts(), [0, 2], [0, 13]],
    ["N2 the end of a round", R1, opts(), [0, 14], [1, 1]],
    ["N3 the end of a round, the next one shorter", R2, opts(), [0, 14], [1, 13]],
    ["N4 a resting one started by hand", R2, opts(), [0, 1], [0, 2]],
    ["N5 one not due started by hand", R2, opts(), [1, 2], [1, 13]],
    ["N6 one dialogue alone", R4, opts(), [0, 1], [1, 1]],
    ["N7 stopped on the new one, since switched off", R2, OFF, [0, 14], [1, 13]],
    ["N8 one dialogue alone, two empty rounds", R8, OFF, [0, 1], [3, 1]],
    [
      "N10 answered By heart while it played",
      course({ learned: FIVE, heart: [4] }),
      opts(),
      [0, 4],
      [0, 14],
    ],
    ["nothing left to play", R6, opts(), [0, 1], null],
    [
      "the new one comes after a later learned one that rests",
      course({ learned: [...FIVE, 17], heart: [17] }),
      opts(),
      [0, 17],
      [0, 14],
    ],
  ];
  it.each(rows)("%s", (_name, dialogues, options, [round, day], expected) => {
    const got = nextPlace(dialogues, { round, day }, options);
    expect(got).toEqual(expected && { round: expected[0], day: expected[1] });
  });
});

describe("where a run picks up", () => {
  it("starts at the first of the round the first time", () => {
    expect(resumePlace(R2, { round: 0, day: null }, opts())).toEqual({ round: 0, day: 2 });
  });
  it("carries on at the dialogue it stopped on", () => {
    expect(resumePlace(R2, { round: 1, day: 3 }, opts())).toEqual({ round: 1, day: 3 });
  });
  it("goes past one that no longer plays", () => {
    expect(resumePlace(R2, { round: 1, day: 1 }, opts())).toEqual({ round: 1, day: 13 });
  });
  it("skips a round answers have emptied", () => {
    expect(resumePlace(R8, { round: 1, day: 1 }, OFF)).toEqual({ round: 3, day: 1 });
  });
  it("is nowhere when everything rests", () => {
    expect(resumePlace(R6, { round: 0, day: 1 }, opts())).toBeNull();
  });
});
