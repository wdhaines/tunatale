import type { SectionType } from "#lib/sectionTypes.js";

import { createLocalPref } from "./localPref.svelte";

// Hands-free mode, persisted so it survives the navigation BETWEEN lessons.
//
// It lives here rather than on the playback controller because the controller
// is per-lesson: the page recreates LessonPlayer via {#key audio.audio_id}, so
// a controller-only flag is destroyed by the very navigation hands-free now
// performs at the end of its pass sequence. The controller still owns the
// runtime flag (setHandsFree drives the advance); this store is what seeds it
// on the far side of a page change.
//
// Two facts, deliberately kept apart:
//   enabled  — the user's setting, localStorage, survives a restart like every
//              other player preference. createLocalPref owns it, including the
//              blocked-storage and no-storage cases.
//   handoff  — a ONE-SHOT baton meaning "this navigation was performed by
//              hands-free, so start playing on arrival". sessionStorage, and
//              consumed on read. Without the distinction, merely opening a
//              lesson with hands-free left on would start playing at you.

const HANDOFF_KEY = "handsFreeHandoff";

// "repeat" is hands-free ON that loops back to this lesson's key phrases
// instead of moving to the next lesson (the user's call, 2026-09-29: a third
// state of the one chip, saved like the other two). The stored strings are the
// modes themselves, so a pre-existing "on" / "off" reads unchanged.
export type HandsFreeMode = "off" | "on" | "repeat";

const pref = createLocalPref<HandsFreeMode>("handsFree", {
  parse: (raw) => (raw === "on" || raw === "repeat" ? raw : "off"),
  serialize: (next) => next,
});

export const handsFreePref = {
  get mode(): HandsFreeMode {
    return pref.value;
  },
  get enabled(): boolean {
    return pref.value !== "off";
  },
  get repeat(): boolean {
    return pref.value === "repeat";
  },
  init: pref.init,
  set: pref.set,

  // Arm the baton immediately before a hands-free navigation.
  armHandoff(): void {
    try {
      sessionStorage.setItem(HANDOFF_KEY, "1");
    } catch {
      // Unarmed means the next page loads paused — the degraded case, not a
      // broken one.
    }
  },

  // Read WITHOUT clearing: the lesson reader asks before the player mounts, so a
  // hand-off into a lesson never opened lands on Listen (which plays) rather
  // than on Read's Outline (where hands-free is suspended). The player still
  // consumes it.
  handoffArmed(): boolean {
    try {
      return sessionStorage.getItem(HANDOFF_KEY) === "1";
    } catch {
      return false;
    }
  },

  // Read-and-clear. One-shot by construction: a reload of the arrival page must
  // not start playing a second time.
  consumeHandoff(): boolean {
    try {
      const armed = sessionStorage.getItem(HANDOFF_KEY) === "1";
      sessionStorage.removeItem(HANDOFF_KEY);
      return armed;
    } catch {
      return false;
    }
  },
};

// Which passes hands-free plays (tunatale-i3ds, the owner's design 2026-12-05):
// long-press the Hands-free chip. Per device, like the mode above. The key holds
// the passes that are OFF, so a missing key — every device before this shipped —
// means every pass on. Key phrases and the affix drill are not choices: they
// always play.
// "role" is take-a-role, the last pass of a dialogue lesson (owner, 2026-12-06:
// "after the English pass", and skippable like the others; tunatale-h0q3.88).
export type HandsFreePass = "natural" | "enunciated" | "english" | "role";

export const HANDS_FREE_PASSES: readonly HandsFreePass[] = [
  "natural",
  "enunciated",
  "english",
  "role",
];

// The controller's track for each pass. Enunciated is the one slow_speed track
// at every Speed level; English is the EN step, whichever variant plays there.
export const PASS_SECTION = {
  natural: "natural_speed",
  enunciated: "slow_speed",
  english: "translated",
  role: "take_role",
} as const satisfies Record<HandsFreePass, SectionType>;

export type DialoguePass = Exclude<HandsFreePass, "role">;
const DIALOGUE_PASSES: readonly DialoguePass[] = ["natural", "enunciated", "english"];

const passesPref = createLocalPref<readonly HandsFreePass[]>("handsFreePassesOff", {
  parse: (raw) => {
    const off = HANDS_FREE_PASSES.filter((p) => (raw ?? "").split(",").includes(p));
    // Every pass off would leave hands-free nothing to play: read it as the default.
    return off.length === HANDS_FREE_PASSES.length ? [] : off;
  },
  serialize: (off) => off.join(","),
});

/**
 * The passes a lesson offers: the dialogue's three, and take-a-role where the lesson has it.
 * A Take a Role lesson (tunatale-h0q3.110) has that pass alone, so it plays even on a device
 * that switched the pass off for dialogue lessons: it is the one pass this lesson has.
 */
export function lessonPasses(hasRole: boolean, roleOnly = false): readonly HandsFreePass[] {
  if (roleOnly) return ["role"];
  return hasRole ? HANDS_FREE_PASSES : HANDS_FREE_PASSES.filter((p) => p !== "role");
}

/** The passes a dialogues-only run plays: those of the three *has* says the lesson has (tunatale-h0q3.120). */
export function dialoguePasses(has: (pass: DialoguePass) => boolean): readonly DialoguePass[] {
  return DIALOGUE_PASSES.filter(has);
}

/** The device's pass choice as one lesson reads it: only the passes that lesson has. */
export interface LessonPasses {
  /** This lesson's passes that are off, in HANDS_FREE_PASSES order. */
  readonly off: readonly HandsFreePass[];
  readonly anyOff: boolean;
  /** One of this lesson's passes is on and the rest are off: that one cannot be turned off. */
  readonly onlyOneOn: boolean;
  /** What the playback controller steps over (setSkippedPasses). */
  readonly skippedSections: SectionType[];
  isOn(pass: HandsFreePass): boolean;
  /** Returns false, changing nothing, when it would turn this lesson's last pass off. */
  setOn(pass: HandsFreePass, on: boolean): boolean;
}

// The choice is per device and a lesson offers some of the passes, so "at least
// one stays on" is counted over the passes THIS lesson has (the owner's call on
// review R2 of PR #520, 2026-12-07): on a lesson without take-a-role, Take a
// Role is not offered and cannot be the one pass left on. A device whose every
// pass THIS lesson has is off (it kept only Take a Role, then opened another
// lesson) plays them all here rather than nothing.
function forLesson(available: readonly HandsFreePass[]): LessonPasses {
  const stored = passesPref.value.filter((p) => available.includes(p));
  const off = stored.length === available.length ? [] : stored;
  return {
    off,
    anyOff: off.length > 0,
    onlyOneOn: available.length - off.length === 1,
    skippedSections: off.map((p) => PASS_SECTION[p]),
    isOn: (pass) => !off.includes(pass),
    setOn(pass, on) {
      const next = new Set(passesPref.value);
      if (on) next.delete(pass);
      else next.add(pass);
      // Shown as all on, the lesson's other passes are on: what the learner sees is what is stored.
      for (const p of available) if (p !== pass && !off.includes(p)) next.delete(p);
      if (available.every((p) => next.has(p))) return false;
      passesPref.set(HANDS_FREE_PASSES.filter((p) => next.has(p)));
      return true;
    },
  };
}

export const handsFreePassesPref = {
  forLesson,
  init: passesPref.init,
};
