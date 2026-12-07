import { createLocalPref } from "./localPref.svelte";

// The Role tab's English chip (tunatale-h0q3.88): whether the learner's lines
// are cued by the line before them ("off", the owner's default 2026-12-06) or
// by their English ("before"). Its own preference, apart from the dialogue's
// English chip: the two choose different things, and the owner is hearing both
// cue forms before any fade rule is fixed.
export type TakeRoleEnglish = "off" | "before";

const pref = createLocalPref<TakeRoleEnglish>("takeRoleEnglish", {
  parse: (raw) => (raw === "before" ? "before" : "off"),
  serialize: (next) => next,
});

export const takeRoleEnglishPref = {
  get englishCue(): boolean {
    return pref.value === "before";
  },
  init: pref.init,
  set: pref.set,
};
