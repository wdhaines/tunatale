/**
 * Everything the reading UI DOES, shared by the lesson page and the review
 * session reader (bd tunatale-9p9d).
 *
 * ⚠️ EXTRACTED RATHER THAN COPIED, and the distinction is the whole point. The
 * session reader first shipped with a hand-rolled transcript because the lesson
 * transcript endpoint missed on a session id; that fork was visibly worse within
 * a day. The user's instruction was "as much like the lesson page as possible,
 * just with a different source" — so the SOURCE is the only parameter, and the
 * behaviour has exactly one implementation.
 *
 * Only two things vary between the two callers:
 *   contentId    — a lesson id or a session id; both are just ids
 *   languageCode — the content's language
 *
 * There is no transcript-fetcher parameter: /api/srs/content/{id}/transcript
 * resolves either, so even the SOURCE is now shared.
 *
 * Everything else (createBaseCard, submitDrill, undoGrade, the tooltip actions)
 * is content-agnostic and always was.
 *
 * The caller keeps ownership of `transcript` and `error` through accessors
 * rather than having them moved in here: the lesson page reads both in several
 * places this module knows nothing about, and taking them over would have
 * turned a behaviour extraction into a rewrite of that page.
 */
import { SvelteMap } from "svelte/reactivity";
import { api } from "#lib/api.js";
import type { GradeRating, TranscriptData, WordToken } from "#lib/api.js";
import { confirmDialog } from "#lib/components/ConfirmDialog.svelte";
import { queueStatsStore } from "#lib/stores/queueStats.svelte.js";
import { t } from "#lib/i18n/i18n.svelte.js";

export interface ReadingActionsOptions {
  contentId: string;
  languageCode: string;
  getTranscript: () => TranscriptData | null;
  setTranscript: (t: TranscriptData) => void;
  setError: (message: string) => void;
}

export interface CreatePhraseArgs {
  text: string;
  word_count: number;
  translation: string;
  lineIndex: number;
  startIdx: number;
  endIdx: number;
  source_sentence?: string;
  source_lesson_id?: string;
  source_line_index?: number;
}

/** "adding" while a word's first card is being made or started, "failed" when that did not work. */
export type WordAddStatus = "adding" | "failed";

// Shared by every page, because an action outlives the page that started it: a
// word tapped, the lesson left and reopened, and the card lands in between (bd
// tunatale-v7c4.3). The reopened page shows the mark and gets the re-read.
const wordAdds = new SvelteMap<string, WordAddStatus>();

interface Reader {
  read: () => Promise<void>;
  setError: (message: string) => void;
  setUndoable: (grade: { itemId: number; direction: "recognition" | "production" }) => void;
}
/** The readers on screen, newest last. */
const onScreen: Reader[] = [];

export function createReadingActions(opts: ReadingActionsOptions) {
  // A just-graded item stays reversible from its popover ("Undo ↩") until
  // something else is graded, the page reloads, or a sync hands the review to
  // Anki (the backend 409s then).
  let undoable = $state<{ itemId: number; direction: "recognition" | "production" } | null>(null);

  // Reads of this page's transcript land in the order they were asked for: the
  // page's own first read, asked before a card existed, may answer after the
  // re-read that shows the card, and must not put the old state back.
  let asked = 0;
  let landed = 0;
  const beginRead = () => {
    const mine = ++asked;
    return () => {
      if (mine < landed) return false;
      landed = mine;
      return true;
    };
  };

  const self: Reader = {
    // No fetcher parameter any more: /api/srs/content/{id}/transcript resolves a
    // lesson OR a review session, so both callers re-read through the same route.
    read: async () => {
      const id = opts.contentId;
      const lands = beginRead();
      const fresh = await api.getTranscript(id);
      if (opts.contentId === id && lands()) opts.setTranscript(fresh);
    },
    setError: opts.setError,
    setUndoable: (grade) => {
      undoable = grade;
    },
  };
  // Where a finished action reports: the reader on screen now, which may not be
  // the one it was started from.
  const shown = () => onScreen.at(-1) ?? self;
  const refetch = () => shown().read();

  const guarded = async (fn: () => Promise<void>) => {
    opts.setError("");
    try {
      await fn();
    } catch (e) {
      shown().setError(e instanceof Error ? e.message : String(e));
    }
  };

  // One action at a time per card, or per word while it has none: a double tap
  // is dropped, a tap on another word is not.
  const wordKey = (word: WordToken) =>
    word.srs_item_id != null
      ? `${opts.languageCode}:item:${word.srs_item_id}`
      : `${opts.languageCode}:lemma:${word.lemma}`;
  const inFlight = new Set<string>();
  const oneAtATime = async (key: string, fn: () => Promise<void>) => {
    if (inFlight.has(key) || wordAdds.get(key) === "adding") return;
    inFlight.add(key);
    await guarded(fn);
    inFlight.delete(key);
    // Held through the re-read, so the word goes from "Adding…" to learning and
    // not by way of "Start learning" again.
    if (wordAdds.get(key) === "adding") wordAdds.delete(key);
  };
  /** Marks the word as being added while *fn* and the re-read run; a failed *fn* leaves it marked failed. */
  const marked = async (word: WordToken, fn: () => Promise<void>) => {
    const key = wordKey(word);
    wordAdds.set(key, "adding");
    try {
      await fn();
    } catch (e) {
      wordAdds.set(key, "failed");
      throw e;
    }
  };

  async function onWordClick(word: WordToken, lineIndex: number, rating: GradeRating = "good") {
    await oneAtATime(wordKey(word), async () => {
      if (word.active_state === "unknown") {
        // Reading an untracked word introduces AND reviews it in one tap: `start`
        // has the server record a first Good on the new card, so it enters
        // learning right away rather than parking at NEW. One request, so no page
        // can load the card ungraded in between. The one-tap introduction has no
        // rating to carry (the "Start learning" button and the keyboard path pass
        // none): it is always Good.
        const sentence = opts.getTranscript()?.dialogue_lines[lineIndex]?.sentence ?? "";
        await marked(word, async () => {
          const created = await api.createBaseCard({
            surface: word.surface,
            lemma: word.lemma,
            sentence,
            language_code: opts.languageCode,
            translation: word.translation ?? "",
            // Where a cloze's sentence translation is looked up (tunatale-0ycs).
            lesson_id: opts.contentId,
            start: true,
          });
          // A function word's base card is a production-only cloze (Tagalog "ba"):
          // the server graded the direction it has, so Undo names that one.
          shown().setUndoable({
            itemId: created.id,
            direction: created.item.directions?.recognition === null ? "production" : "recognition",
          });
        });
      } else if (word.is_due && word.active_direction && word.srs_item_id != null) {
        const direction = word.active_direction as "recognition" | "production";
        await api.submitDrill(word.srs_item_id, direction, rating);
        shown().setUndoable({ itemId: word.srs_item_id, direction });
      } else if (word.recognition_reviewable && word.srs_item_id != null) {
        // Read-ahead: reading a not-due word is a valid RECOGNITION review.
        // Always grade the literal recognition direction — never
        // active_direction, which flips to production once recognition
        // graduates (that would silently grade the wrong card).
        await api.submitDrill(word.srs_item_id, "recognition", rating);
        shown().setUndoable({ itemId: word.srs_item_id, direction: "recognition" });
      } else if (word.active_state === "new" && word.active_direction && word.srs_item_id != null) {
        // A card that exists but was never started (a sync-minted cloze such as
        // Tagalog "ang") is not due, so none of the branches above apply. Same
        // one-tap introduction as an untracked word; last, so a due or
        // review-ahead grade always wins.
        const itemId = word.srs_item_id;
        const direction = word.active_direction as "recognition" | "production";
        // Still the literal Good: the one-tap introduction carries no rating.
        await marked(word, async () => {
          await api.submitDrill(itemId, direction, "good");
          shown().setUndoable({ itemId, direction });
        });
      } else {
        return;
      }
      await refetch();
      // A grade changes the review counts; keep the shared nav badge truthful.
      queueStatsStore.refresh();
    });
  }

  async function onCollocationStateChange(span_id: number, rating: GradeRating = "good") {
    await oneAtATime(`${opts.languageCode}:item:${span_id}`, async () => {
      await api.submitDrill(span_id, "recognition", rating);
      shown().setUndoable({ itemId: span_id, direction: "recognition" });
      await refetch();
    });
  }

  async function onUndoGrade(itemId: number, direction: "recognition" | "production") {
    // Either way the snapshot is spent: success restores it, failure means a
    // newer grade or a sync invalidated it — drop the Undo button regardless.
    undoable = null;
    await guarded(async () => {
      await api.undoGrade(itemId, direction);
      await refetch();
    });
  }

  async function onCreatePhrase(args: CreatePhraseArgs) {
    await guarded(async () => {
      await api.createSRSItem({
        text: args.text,
        language_code: opts.languageCode,
        word_count: args.word_count,
        translation: args.translation,
        source_sentence: args.source_sentence,
        source_lesson_id: args.source_lesson_id,
        source_line_index: args.source_line_index,
      });
      await refetch();
    });
  }

  const tooltipActions = {
    onCreateInflection: async (word: WordToken, sentence: string) =>
      guarded(async () => {
        await api.createInflectionCloze({
          surface: word.surface,
          lemma: word.lemma,
          feature: word.inflection_feature!,
          sentence,
          language_code: opts.languageCode,
          lesson_id: opts.contentId,
          translation: word.translation ?? "",
        });
        await refetch();
      }),
    // The word's card means something else than the lesson's gloss: make a
    // second card for the gloss's meaning (bd tunatale-ceuc). Only offered
    // where the two disagree, so the word has a card and a gloss by then.
    onCreateSense: async (word: WordToken, sentence: string) =>
      guarded(async () => {
        await api.createSenseCard({
          item_id: word.srs_item_id!,
          surface: word.surface,
          sentence,
          language_code: opts.languageCode,
          translation: word.gloss!,
        });
        // The backend picks among a spelling's cards by the gloss, so the
        // re-read shows the word on its new card.
        await refetch();
        queueStatsStore.refresh();
      }),
    onSetState: async (id: number, state: string) => {
      // Reset-to-new forgets the card in Anki too (re-learn from scratch), so
      // confirm before discarding the schedule. Other states are label-only.
      if (
        state === "new" &&
        !(await confirmDialog(t("readingActions.confirmResetWord"), { destructive: true }))
      ) {
        return;
      }
      await guarded(async () => {
        await api.setSRSItemState(id, state);
        await refetch();
      });
    },
    onUntrack: async (id: number) =>
      guarded(async () => {
        await api.untrackSRSItem(id);
        await refetch();
      }),
    onUnignore: async (id: number) =>
      guarded(async () => {
        await api.suspendSRSItem(id, false);
        await refetch();
      }),
    onIgnoreLemma: async (lemma: string) =>
      guarded(async () => {
        await api.ignoreLemma(lemma, opts.languageCode);
        await refetch();
      }),
    onUnignoreLemma: async (lemma: string) =>
      guarded(async () => {
        await api.unignoreLemma(lemma, opts.languageCode);
        await refetch();
      }),
    // The dashed "no card" produce rail (bd tunatale-dvdm.4). Records the ask;
    // a sync's production mint makes the card (once its picture is staged),
    // bringing the word to the front; the re-read shows
    // "a sync will add it" until then.
    onRequestProduction: async (word: WordToken) =>
      guarded(async () => {
        await api.requestProduction(word.srs_item_id!);
        await refetch();
      }),
    onRestoreKnown: async (id: number) =>
      guarded(async () => {
        await api.restoreKnown(id);
        await refetch();
      }),
    // Match on item id only — grading recognition can graduate it, flipping the
    // refetched word's active_direction to production; the undo must still hit
    // the direction that was actually graded (stored in `undoable`).
    isGradeUndoable: (word: WordToken) => undoable != null && word.srs_item_id === undoable.itemId,
    onUndoGrade: async (_word: WordToken) => {
      if (undoable != null) await onUndoGrade(undoable.itemId, undoable.direction);
    },
    // Blur-as-cloze reader (bd tunatale-dvdm.3): grade the word's PRODUCTION
    // direction through the review queue's own endpoint — the same
    // drill_feedback that writes the revlog row, marks the card dirty for the
    // sync push and advances the learning cutoff. Never a second grading path.
    // This is a real review and is charged like one.
    onProductionGrade: async (word: WordToken, rating: GradeRating) => {
      const itemId = word.srs_item_id;
      if (itemId == null) return;
      await oneAtATime(wordKey(word), async () => {
        await api.submitDrill(itemId, "production", rating);
        shown().setUndoable({ itemId, direction: "production" });
        await refetch();
        queueStatsStore.refresh();
      });
    },
    // Only a word the tap would start: once it is learning, a mark left over
    // from an earlier failure says nothing about it.
    wordAddStatus: (word: WordToken): WordAddStatus | null =>
      word.active_state === "unknown" || word.active_state === "new"
        ? (wordAdds.get(wordKey(word)) ?? null)
        : null,
  };

  // A collocation undo is always a RECOGNITION undo — collocations have no
  // production direction. The rule lived as an inline arrow in two templates;
  // it belongs here, once, with the reason attached.
  const onCollocationUndo = (spanId: number) => onUndoGrade(spanId, "recognition");

  return {
    onWordClick,
    onCollocationStateChange,
    onUndoGrade,
    onCollocationUndo,
    onCreatePhrase,
    tooltipActions,

    /** The page's own transcript read starts here; the returned check says whether its answer may land. */
    beginRead,
    /** This reader is on screen until the returned function runs (LessonReader does both). */
    attach: () => {
      onScreen.push(self);
      return () => {
        onScreen.splice(onScreen.indexOf(self), 1);
      };
    },

    /**
     * Everything <Transcript> needs, as one object to spread.
     *
     * Handed over whole rather than listed prop-by-prop at each call site: six
     * identical lines in two templates is exactly the duplication this module
     * exists to remove, and the set can now grow without editing both pages.
     * Reading `undoable` here keeps the spread reactive, so a graded word's
     * rating row gives way to "Undo ↩" through it.
     */
    get transcriptProps() {
      return {
        onWordClick,
        onCollocationStateChange,
        undoableItemId: undoable?.itemId ?? null,
        onCollocationUndo,
        onCreatePhrase,
        tooltipActions,
        // Read's Cloze… (tunatale-h0q3.69): its lines are this content's, and a save re-reads the transcript.
        contentId: opts.contentId,
        onLinesSaved: refetch,
      };
    },
  };
}
