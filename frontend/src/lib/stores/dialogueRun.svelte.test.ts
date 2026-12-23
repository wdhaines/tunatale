/** A dialogues-only run as the device keeps it (tunatale-h0q3.119, .120). */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import type { CurriculumDialogue } from "#lib/api.js";

vi.mock("#lib/api.js", () => ({
  api: { getCurriculumDialogues: vi.fn(), setDialogueFamiliarity: vi.fn() },
}));

import { api } from "#lib/api.js";
import { REFRESH_MS, dialogueRun } from "./dialogueRun.svelte.js";

const list = vi.mocked(api.getCurriculumDialogues);
const save = vi.mocked(api.setDialogueFamiliarity);

const dialogue = (day: number, over: Partial<CurriculumDialogue> = {}): CurriculumDialogue => ({
  day,
  lesson_id: `l${day}`,
  title: `Dialogue ${day}`,
  learned: true,
  familiarity: "learning",
  seconds: { natural: 60, enunciated: 90, english: 120 },
  ...over,
});
const THREE = [dialogue(1), dialogue(2), dialogue(3, { learned: false })];
const trace = () => JSON.parse(localStorage.getItem("mediaTraceLog") ?? "[]") as string[];

beforeEach(async () => {
  localStorage.clear();
  localStorage.setItem("mediaTrace", "on");
  dialogueRun.reset();
  vi.resetAllMocks();
  list.mockResolvedValue(THREE);
  await dialogueRun.load("c");
});
afterEach(() => vi.useRealTimers());

describe("what is stored", () => {
  it("survives a restart, per course", () => {
    dialogueRun.start("c", { round: 2, day: 2 });
    dialogueRun.setIncludeNew("c", false);
    dialogueRun.reset();
    expect(dialogueRun.get("c")).toEqual({
      active: true,
      round: 2,
      day: 2,
      includeNew: false,
      all: false,
      dialogues: THREE,
    });
    expect(dialogueRun.get("other").dialogues).toEqual([]);
  });

  it.each(["not json", "null", '{"c": null}', '{"c": {"active": true, "round": "1"}}'])(
    "reads %s as never started",
    (raw) => {
      localStorage.setItem("dialogueRuns", raw);
      dialogueRun.reset();
      expect(dialogueRun.get("c")).toMatchObject({ active: false, round: 0, day: null });
    },
  );
});

describe("which lesson is in the run", () => {
  it("the one it is on, a reload included", () => {
    dialogueRun.start("c", { round: 1, day: 2 });
    expect(dialogueRun.arrive("c", 2)).toEqual({ round: 1, day: 2 });
    expect(dialogueRun.arrive("c", 2)).toEqual({ round: 1, day: 2 });
  });

  it("opening another lesson ends it and keeps the place", () => {
    dialogueRun.start("c", { round: 1, day: 2 });
    expect(dialogueRun.arrive("c", 1)).toBeNull();
    expect(dialogueRun.arrive("c", 2)).toBeNull();
    expect(dialogueRun.resume("c")).toEqual({ round: 1, day: 2 });
  });

  it("opening another course's lesson of the same day ends it too", () => {
    dialogueRun.start("c", { round: 0, day: 2 });
    expect(dialogueRun.arrive("other", 2)).toBeNull();
    expect(dialogueRun.get("c").active).toBe(false);
  });
});

describe("the new one's switch", () => {
  it("leaves it out of the round", () => {
    dialogueRun.setIncludeNew("c", false);
    expect(dialogueRun.round("c", 0)?.days).toEqual([1, 2]);
  });
  it("cannot leave out the only one there is", async () => {
    list.mockResolvedValue([dialogue(1, { learned: false })]);
    await dialogueRun.load("c");
    dialogueRun.setIncludeNew("c", false);
    expect(dialogueRun.round("c", 0)?.days).toEqual([1]);
  });
});

describe("an answer", () => {
  it("changes the rounds at once and is sent", async () => {
    let done!: () => void;
    save.mockReturnValue(new Promise((r) => (done = () => r({ day: 1, familiarity: "by_heart" }))));
    const saved = dialogueRun.answer("c", 1, "by_heart");
    expect(dialogueRun.round("c", 0)?.days).toEqual([2, 3]);
    done();
    expect(await saved).toBe(true);
    expect(save).toHaveBeenCalledWith("c", 1, "by_heart");
  });
  it("is sent for a dialogue this device has no list of yet: the Grade page asks too", async () => {
    save.mockResolvedValue({ day: 9, familiarity: "well" });
    expect(await dialogueRun.answer("other", 9, "well")).toBe(true);
    expect(save).toHaveBeenCalledWith("other", 9, "well");
    save.mockRejectedValue(new Error("offline"));
    expect(await dialogueRun.answer("other", 9, "by_heart")).toBe(false);
    expect(dialogueRun.get("other").dialogues).toEqual([]);
  });
  it("goes back when it could not be saved", async () => {
    save.mockRejectedValue(new Error("offline"));
    expect(await dialogueRun.answer("c", 1, "by_heart")).toBe(false);
    expect(dialogueRun.round("c", 0)?.days).toEqual([1, 2, 3]);
  });
});

describe("moving on", () => {
  it("goes by a fresh list, and remembers the place", async () => {
    dialogueRun.start("c", { round: 0, day: 1 });
    list.mockResolvedValue([dialogue(1), dialogue(2, { lesson_id: "l2-corrected" })]);
    await dialogueRun.refresh("c");
    const next = dialogueRun.next("c", { round: 0, day: 1 })!;
    expect(next).toEqual({ round: 0, day: 2 });
    expect(dialogueRun.lessonOf("c", next)).toBe("l2-corrected");
    // Not on it until it opens: a reload before then is still dialogue 1 (tunatale-h0q3.124).
    expect(dialogueRun.get("c").day).toBe(1);
    dialogueRun.moveTo("c", next);
    expect(dialogueRun.arrive("c", 2)).toEqual({ round: 0, day: 2 });
  });

  it("goes by the stored list with no network, and the trace says so", async () => {
    dialogueRun.start("c", { round: 0, day: 1 });
    list.mockRejectedValue(new Error("offline"));
    await dialogueRun.refresh("c");
    expect(dialogueRun.next("c", { round: 0, day: 1 })?.day).toBe(2);
    expect(trace().some((l) => l.endsWith("handoff:dialogues-failed err=Error: offline"))).toBe(
      true,
    );
  });

  it("goes by the stored list when the answer is slow", async () => {
    vi.useFakeTimers();
    dialogueRun.start("c", { round: 0, day: 1 });
    list.mockReturnValue(new Promise(() => {}));
    const refreshed = dialogueRun.refresh("c");
    await vi.advanceTimersByTimeAsync(REFRESH_MS);
    await refreshed;
    expect(dialogueRun.next("c", { round: 0, day: 1 })).toEqual({ round: 0, day: 2 });
  });

  it("is over when everything rests", async () => {
    list.mockResolvedValue([dialogue(1, { familiarity: "by_heart" })]);
    await dialogueRun.refresh("c");
    expect(dialogueRun.next("c", { round: 0, day: 1 })).toBeNull();
  });

  it("plays resting ones too when it was started with Play them all", async () => {
    const resting = [
      dialogue(1, { familiarity: "by_heart" }),
      dialogue(2, { familiarity: "by_heart" }),
    ];
    list.mockResolvedValue(resting);
    await dialogueRun.load("c");
    expect(dialogueRun.resume("c")).toBeNull();
    dialogueRun.start("c", dialogueRun.resume("c", true)!, true);
    expect(dialogueRun.next("c", { round: 0, day: 1 })?.day).toBe(2);
  });
});
