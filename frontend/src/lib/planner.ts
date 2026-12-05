/**
 * Pure helpers for the curriculum-planner chat page.
 *
 * The chat transcript shown in the UI is session-local: the server keeps its
 * own copy inside Curriculum.metadata for prompt context, but GET /{id}
 * doesn't expose it, so the page accumulates messages from turn responses.
 */
import type { ProposedBatch } from "./api";
import { t } from "#lib/i18n/i18n.svelte.js";

export interface ChatMessage {
  role: "user" | "planner" | "event";
  content: string;
}

/** Immutable reducer: one completed turn appends the user message and the reply. */
export function appendTurn(
  messages: ChatMessage[],
  userMessage: string,
  reply: string,
): ChatMessage[] {
  return [...messages, { role: "user", content: userMessage }, { role: "planner", content: reply }];
}

/**
 * The batch's span in learner-facing positions, not day keys — a batch proposed
 * after a deletion is keyed off the highest day (e.g. 7, 8) while it reads as
 * the 6th and 7th days of the plan.
 */
export function batchRange(proposed: ProposedBatch): { start: number; end: number } {
  return {
    start: proposed.days[0].position,
    end: proposed.days[proposed.days.length - 1].position,
  };
}

/** Session-local mirror of the event entry the server writes on commit. */
export function commitEvent(proposed: ProposedBatch): ChatMessage {
  const { start, end } = batchRange(proposed);
  const content =
    start === end
      ? t("planner.committedDay", { start })
      : t("planner.committedDays", { start, end });
  return { role: "event", content };
}

/** Keep the batch-size input sane: integer, 1..14, NaN → the default of 5. */
export function clampBatchSize(value: number): number {
  if (Number.isNaN(value)) return 5;
  return Math.min(14, Math.max(1, Math.floor(value)));
}
