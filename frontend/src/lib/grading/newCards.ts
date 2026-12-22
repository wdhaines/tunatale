/**
 * What the Grade page's New cards list knows of a suggestion, and of the day's budget (tunatale-h0q3.116).
 * Design: .beads-tasks/briefs/design-grade-drill-lesson-2026-12-21.md § Step 2.
 */
import type { GradePlan } from "#lib/api.js";
import { t, type MessageKey } from "#lib/i18n/i18n.svelte.js";

type Plan = GradePlan["suggestions"];
type Drill = Plan["drills"][number]["drill"];

interface Offer {
  key: string;
  /** The day's budget reaches it: on by default. */
  fits: boolean;
}
export interface TextSuggestion extends Offer {
  kind: "word" | "contrast";
  text: string;
  gloss: string;
}
export interface DrillSuggestion extends Offer {
  kind: "drill";
  /** Turned off on an earlier Save (tunatale-5i1p.17): shown Off, and not waiting for budget. */
  wasOff: boolean;
  drill: Drill;
  instruction: string;
}
export type Suggestion = TextSuggestion | DrillSuggestion;

export function suggestionsOf(s: Plan): Suggestion[] {
  return [
    ...s.words.map((w) => ({
      kind: "word" as const,
      key: w.key,
      text: w.text,
      gloss: w.gloss,
      fits: w.will_create,
    })),
    ...s.contrast.map((c) => ({
      kind: "contrast" as const,
      key: c.form,
      text: c.form,
      gloss: c.english,
      fits: c.will_create,
    })),
    // The lesson's drill cards (tunatale-5i1p.12): minted by this Save unless turned off.
    ...s.drills.map((d) => ({
      kind: "drill" as const,
      key: d.key,
      fits: d.will_create,
      wasOff: d.turned_off,
      drill: d.drill,
      instruction: d.instruction,
    })),
  ];
}

export const isDrill = (s: Suggestion): s is DrillSuggestion => s.kind === "drill";
/** Past the day's budget. A card the learner turned off is not waiting. */
export const waits = (s: Suggestion): boolean => !s.fits && !(isDrill(s) && s.wasOff);

const TASK: Record<Drill["kind"], MessageKey> = {
  substitution: "gradePage.taskSubstitution",
  transformation: "gradePage.taskTransformation",
  true_false: "gradePage.taskTrueFalse",
  choice: "gradePage.taskChoice",
  question_answer: "gradePage.taskQuestion",
};
/** What the drill asks: the lesson's own line, else its kind's. */
export const taskOf = (s: DrillSuggestion): string => s.instruction || t(TASK[s.drill.kind]);

/** One question drill's cards share a heading; every other drill makes one card. */
export const drillOf = (s: DrillSuggestion): string =>
  s.drill.kind === "question_answer" ? s.key.replace(/:\d+$/, "") : s.key;

function usedBy(use: Plan["budget"]["used_by"][number]): string {
  const { count } = use;
  switch (use.kind) {
    case "lesson":
      return t("gradePage.usedByLesson", { count, title: use.title as string });
    case "labels":
      return t("gradePage.usedByLabels", { count });
    case "review":
      return t("gradePage.usedByReview", { count });
    case "other":
      return t("gradePage.usedByOther", { count });
  }
}

/**
 * What a card past the budget says on its button. The sync brings a waiting drill card on its own
 * (tunatale-h0q3.117); with no sync, and for a word, only another Save does.
 */
export const waitLabel = (s: Suggestion, syncs: boolean): string =>
  t(syncs && isDrill(s) ? "gradePage.drillLater" : "gradePage.notToday");

/** How the *waiting* cards get added. */
function comeLine(suggestions: Suggestion[], waiting: Suggestion[], syncs: boolean): string {
  if (!syncs || !waiting.some(isDrill)) return t("gradePage.budgetMore");
  if (!waiting.every(isDrill)) return t("gradePage.drillsCome");
  return t(suggestions.some((s) => s.fits) ? "gradePage.restCome" : "gradePage.theseCome");
}

/**
 * Why some of *suggestions* wait: how many fit, what used the day's new cards, and how the rest get added
 * (*syncs*: the sync brings the drill cards). Null when none waits.
 */
export function budgetNote(
  suggestions: Suggestion[],
  budget: Plan["budget"],
  syncs: boolean,
): { lead: string; used: string; more: string } | null {
  const waitingCards = suggestions.filter(waits);
  const waiting = waitingCards.length;
  if (waiting === 0) return null;
  const lead =
    budget.left === 0
      ? t("gradePage.budgetUsedUp", { count: budget.cap })
      : t("gradePage.budgetSplit", {
          fit: t("gradePage.budgetFit", { count: suggestions.filter((s) => s.fits).length }),
          wait: t("gradePage.budgetWait", { count: waiting }),
        });
  const used = budget.used_by.map(usedBy).join(", ");
  return { lead, used: used && `${used}.`, more: comeLine(suggestions, waitingCards, syncs) };
}
