// The confirming step of every irreversible action stays English, in every
// language (owner, 2026-12-05; design-xqqz4-switch-rule-2026-12.md § 4). The
// first tap (Delete) and a confirm dialog's buttons switch like any label,
// because the English message beside them says what will happen; that message
// never switches. resolve() checks this list before the switched set, so even
// ?ui-preview=all shows these in English.
//
// Every key passed to confirmDialog() as its message must be here:
// neverSwitch.test.ts scans src and fails the gate on one that is not.
import type { MessageKey } from "./i18n.svelte";

export const NEVER_SWITCH: ReadonlySet<MessageKey> = new Set<MessageKey>([
  // Two-tap deletes: the second tap's label is the confirmation.
  "curriculum.confirmDelete",
  "curriculum.confirmDeleteTopic",
  "lessonPage.confirmDelete",
  "manualStory.confirmDelete",
  "reviewSessionPage.confirmDelete",
  // confirmDialog() messages.
  "cards.confirmBulkDelete",
  "cards.confirmDeleteItem",
  "cards.confirmResetItem",
  "lessonPage.confirmRegenerate",
  "readingActions.confirmResetWord",
  "review.confirmCommitGrades",
  "reviewSessions.confirmRewrite",
]);
