import { describe, it, expect, beforeEach, vi } from "vitest";

import {
  HANDS_FREE_PASSES,
  handsFreePassesPref,
  handsFreePref,
  lessonPasses,
} from "./handsFreePref.svelte";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  handsFreePref.init();
});

describe("handsFreePref.enabled", () => {
  it("defaults to off when storage is empty", () => {
    handsFreePref.init();
    expect(handsFreePref.enabled).toBe(false);
  });

  it("reads a stored 'on' as enabled", () => {
    localStorage.setItem("handsFree", "on");
    handsFreePref.init();
    expect(handsFreePref.enabled).toBe(true);
  });

  it("ignores garbage and stays off", () => {
    localStorage.setItem("handsFree", "banana");
    handsFreePref.init();
    expect(handsFreePref.enabled).toBe(false);
  });

  it("set writes through, so the next lesson's mount sees it", () => {
    handsFreePref.set("on");
    expect(localStorage.getItem("handsFree")).toBe("on");
    handsFreePref.init();
    expect(handsFreePref.enabled).toBe(true);
    expect(handsFreePref.repeat).toBe(false);
  });

  // Repeat lesson, the third state (the user's call, 2026-09-29): saved like
  // hands-free, and hands-free is ON in it.
  it("repeat is saved, survives a re-init, and counts as enabled", () => {
    handsFreePref.set("repeat");
    expect(localStorage.getItem("handsFree")).toBe("repeat");
    handsFreePref.init();
    expect(handsFreePref.mode).toBe("repeat");
    expect(handsFreePref.enabled).toBe(true);
    expect(handsFreePref.repeat).toBe(true);
  });

  it("set('off') turns both off", () => {
    handsFreePref.set("repeat");
    handsFreePref.set("off");
    expect(localStorage.getItem("handsFree")).toBe("off");
    expect(handsFreePref.enabled).toBe(false);
    expect(handsFreePref.repeat).toBe(false);
  });

  it("survives a blocked localStorage rather than breaking the toggle", () => {
    const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    const put = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => handsFreePref.init()).not.toThrow();
    expect(handsFreePref.enabled).toBe(false);
    expect(() => handsFreePref.set("on")).not.toThrow();
    expect(handsFreePref.enabled).toBe(true); // in-memory still tracks the click
    get.mockRestore();
    put.mockRestore();
  });
});

describe("handsFreePref handoff baton", () => {
  it("is not armed by default — opening a lesson must not start playing", () => {
    expect(handsFreePref.consumeHandoff()).toBe(false);
  });

  it("armHandoff arms it exactly once; a second read is false", () => {
    handsFreePref.armHandoff();
    expect(handsFreePref.consumeHandoff()).toBe(true);
    // ⚠️ The one-shot IS the feature: a reload of the arrival page re-runs
    // onMount, and without the clear it would start playing again on every
    // refresh for the rest of the session.
    expect(handsFreePref.consumeHandoff()).toBe(false);
  });

  it("lives in sessionStorage, not localStorage — a baton is not a preference", () => {
    handsFreePref.armHandoff();
    expect(sessionStorage.getItem("handsFreeHandoff")).toBe("1");
    expect(localStorage.getItem("handsFreeHandoff")).toBeNull();
  });

  it("is independent of enabled: arming does not turn hands-free on", () => {
    handsFreePref.armHandoff();
    expect(handsFreePref.enabled).toBe(false);
  });

  it("can be looked at without being used up (the reader picks Listen for a hand-off)", () => {
    expect(handsFreePref.handoffArmed()).toBe(false);
    handsFreePref.armHandoff();
    expect(handsFreePref.handoffArmed()).toBe(true);
    expect(handsFreePref.handoffArmed()).toBe(true);
    expect(handsFreePref.consumeHandoff()).toBe(true);
    expect(handsFreePref.handoffArmed()).toBe(false);
  });

  it("survives a blocked sessionStorage", () => {
    const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    const put = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => handsFreePref.armHandoff()).not.toThrow();
    expect(handsFreePref.consumeHandoff()).toBe(false);
    expect(handsFreePref.handoffArmed()).toBe(false);
    get.mockRestore();
    put.mockRestore();
  });
});

// tunatale-i3ds: which passes hands-free plays, per device. Stored as the passes
// that are OFF, so a device that never opened the popover has every pass on.

function seeded(raw: string | null) {
  localStorage.clear();
  if (raw === null) localStorage.removeItem("handsFreePassesOff");
  else localStorage.setItem("handsFreePassesOff", raw);
  handsFreePassesPref.init();
  return handsFreePassesPref.forLesson(HANDS_FREE_PASSES);
}

describe("handsFreePassesPref", () => {
  it("a missing key means every pass on", () => {
    const p = seeded(null);
    expect(p.off).toEqual([]);
    expect(p.isOn("natural") && p.isOn("enunciated") && p.isOn("english") && p.isOn("role")).toBe(
      true,
    );
    expect(p.anyOff).toBe(false);
    expect(p.skippedSections).toEqual([]);
  });

  it("'enunciated' turns only Enunciated off", () => {
    const p = seeded("enunciated");
    expect(p.off).toEqual(["enunciated"]);
    expect(p.isOn("enunciated")).toBe(false);
    expect(p.isOn("natural")).toBe(true);
    expect(p.anyOff).toBe(true);
    expect(p.skippedSections).toEqual(["slow_speed"]);
  });

  it("unknown tokens are dropped", () => {
    const p = seeded("bogus,english");
    expect(p.off).toEqual(["english"]);
    expect(p.skippedSections).toEqual(["translated"]);
  });

  it("a value that would turn every pass off reads as all on", () => {
    expect(seeded("natural,enunciated,english,role").off).toEqual([]);
  });

  it("Take a Role maps to the take_role track (tunatale-h0q3.88)", () => {
    expect(seeded("role").skippedSections).toEqual(["take_role"]);
  });

  it("Natural maps to the natural_speed track", () => {
    expect(seeded("natural").skippedSections).toEqual(["natural_speed"]);
  });

  it("setOn writes through as the off-list and survives a re-init", () => {
    expect(seeded(null).setOn("enunciated", false)).toBe(true);
    expect(localStorage.getItem("handsFreePassesOff")).toBe("enunciated");
    handsFreePassesPref.forLesson(HANDS_FREE_PASSES).setOn("english", false);
    handsFreePassesPref.init();
    expect(handsFreePassesPref.forLesson(HANDS_FREE_PASSES).off).toEqual(["enunciated", "english"]);
    handsFreePassesPref.forLesson(HANDS_FREE_PASSES).setOn("enunciated", true);
    expect(localStorage.getItem("handsFreePassesOff")).toBe("english");
  });

  it("turning off the last pass that is on is refused", () => {
    const p = seeded("natural,english,role");
    expect(p.onlyOneOn).toBe(true);
    expect(p.setOn("enunciated", false)).toBe(false);
    expect(p.isOn("enunciated")).toBe(true);
    expect(localStorage.getItem("handsFreePassesOff")).toBe("natural,english,role");
  });
});

// Review R2 of PR #520, the owner's call 2026-12-07: the guard counts the passes
// the LESSON has. Take a Role is offered only on a take-a-role lesson.
describe("handsFreePassesPref, per lesson", () => {
  const dialogue = lessonPasses(false);

  it("a lesson without take-a-role offers the three dialogue passes", () => {
    expect(dialogue).toEqual(["natural", "enunciated", "english"]);
    expect(lessonPasses(true)).toEqual(HANDS_FREE_PASSES);
  });

  it("R6 (h0q3.110): a Take a Role lesson offers only Take a Role, and plays it with the pass off", () => {
    expect(lessonPasses(true, true)).toEqual(["role"]);
    seeded("role");
    const p = handsFreePassesPref.forLesson(lessonPasses(true, true));
    expect(p.skippedSections).toEqual([]);
    expect(p.isOn("role")).toBe(true);
    expect(p.setOn("role", false)).toBe(false);
  });

  it("on such a lesson the last dialogue pass cannot be turned off, whatever Take a Role is", () => {
    seeded("natural,english");
    const p = handsFreePassesPref.forLesson(dialogue);
    expect(p.onlyOneOn).toBe(true);
    expect(p.setOn("enunciated", false)).toBe(false);
    expect(localStorage.getItem("handsFreePassesOff")).toBe("natural,english");
  });

  it("Take a Role off is kept but not counted where the lesson has no take-a-role", () => {
    seeded("role,english");
    const p = handsFreePassesPref.forLesson(dialogue);
    expect(p.off).toEqual(["english"]);
    expect(p.skippedSections).toEqual(["translated"]);
    expect(p.setOn("natural", false)).toBe(true);
    expect(localStorage.getItem("handsFreePassesOff")).toBe("natural,english,role");
  });

  it("a device that kept only Take a Role plays every dialogue pass on a lesson without it", () => {
    seeded("natural,enunciated,english");
    expect(handsFreePassesPref.forLesson(HANDS_FREE_PASSES).skippedSections).toEqual([
      "natural_speed",
      "slow_speed",
      "translated",
    ]);
    const p = handsFreePassesPref.forLesson(dialogue);
    expect(p.off).toEqual([]);
    expect(p.skippedSections).toEqual([]);
    expect(p.anyOff).toBe(false);
    expect(dialogue.every((pass) => p.isOn(pass))).toBe(true);
  });

  it("there, unticking one pass leaves the other two on, as shown", () => {
    seeded("natural,enunciated,english");
    expect(handsFreePassesPref.forLesson(dialogue).setOn("enunciated", false)).toBe(true);
    expect(localStorage.getItem("handsFreePassesOff")).toBe("enunciated");
    expect(handsFreePassesPref.forLesson(dialogue).off).toEqual(["enunciated"]);
  });
});
