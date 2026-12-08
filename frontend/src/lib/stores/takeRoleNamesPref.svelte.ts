import { createLocalPref } from "./localPref.svelte";

// The Role tab's Names chip (tunatale-h0q3.92): whether the narrator says each
// speaker's name at every change of turn, the learner's own name being the
// signal to speak. On by default (the owner, 2026-12-07: "on until I turn them
// off"), and its own preference beside the English chip's.
export type TakeRoleNames = "on" | "off";

const pref = createLocalPref<TakeRoleNames>("takeRoleNames", {
  parse: (raw) => (raw === "off" ? "off" : "on"),
  serialize: (next) => next,
});

export const takeRoleNamesPref = {
  get names(): boolean {
    return pref.value === "on";
  },
  init: pref.init,
  set: pref.set,
};
