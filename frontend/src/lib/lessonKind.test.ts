import { describe, it, expect } from "vitest";
import { isDrillOnly, isRoleOnly } from "./lessonKind";
import type { LessonDrill, ReadableLesson } from "./api";

const drill: LessonDrill = {
  pattern: "mo-mi",
  title: "Affix drill: mo- / mi-",
  labels: [],
  roots: [],
};
const section = (type: string) => ({ type, phrases: [] });
const lesson = (types: string[], withDrill: LessonDrill | null | undefined): ReadableLesson => ({
  id: "l1",
  language_code: "ceb",
  key_phrases: [],
  sections: types.map(section),
  drill: withDrill,
});

describe("isDrillOnly", () => {
  it("is true of a lesson whose every section is the drill", () => {
    expect(isDrillOnly(lesson(["affix_drill"], drill))).toBe(true);
  });

  it("is true of a lesson of authored drills alone, which has no affix-drill table", () => {
    // A Wolff Practice lesson (bd tunatale-h0q3.58): its drills come from the
    // lesson file, so `drill` (the affix drill's table) is absent.
    expect(isDrillOnly(lesson(["affix_drill"], null))).toBe(true);
    expect(isDrillOnly(lesson(["affix_drill"], undefined))).toBe(true);
  });

  it("is false of a lesson with no sections at all", () => {
    expect(isDrillOnly(lesson([], drill))).toBe(false);
  });

  it("is false of a story lesson that ends with a drill", () => {
    expect(isDrillOnly(lesson(["key_phrases", "natural_speed", "affix_drill"], drill))).toBe(false);
  });

  it("is false of a lesson with no drill, whether the field is null or absent", () => {
    expect(isDrillOnly(lesson(["natural_speed"], null))).toBe(false);
    expect(isDrillOnly(lesson(["natural_speed"], undefined))).toBe(false);
  });
});

// Take a Role as its own lesson (tunatale-h0q3.110): the learner's turns alone.
describe("isRoleOnly", () => {
  it("is true of a lesson whose every section is a take-a-role track", () => {
    expect(isRoleOnly(lesson(["take_role", "take_role"], null))).toBe(true);
  });

  it("is false of a dialogue lesson that ends with take-a-role", () => {
    expect(isRoleOnly(lesson(["natural_speed", "take_role"], null))).toBe(false);
  });

  it("is false of a lesson with no sections, and of a drill lesson", () => {
    expect(isRoleOnly(lesson([], null))).toBe(false);
    expect(isRoleOnly(lesson(["affix_drill"], null))).toBe(false);
  });

  it("a role lesson is not a drill lesson", () => {
    expect(isDrillOnly(lesson(["take_role"], null))).toBe(false);
  });
});
