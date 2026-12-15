/**
 * Pure helpers for the Grade page (tunatale-5i1p.3): the range steps, the due
 * tag, and where a production card sits in its lesson line.
 *
 * Kept out of the component so each rule is one function with its own test.
 */
import type { GradePlanCard, TranscriptData, WordToken } from "#lib/api.js";
import { t } from "#lib/i18n/i18n.svelte.js";

/** A range of days, or null for every gradable row ("all"). */
export type GradeRange = number | null;

export const RANGE_PRESETS: readonly GradeRange[] = [0, 3, 7, null];
export const DEFAULT_RANGE: GradeRange = 3;
/** The − / + steps stay inside 0..MAX_RANGE; − from "all" lands here. */
export const MAX_RANGE = 30;
export const ALL_STEP_DOWN = 14;

export function stepRange(range: GradeRange, delta: -1 | 1): GradeRange {
  if (range === null) return delta < 0 ? ALL_STEP_DOWN : null;
  return Math.min(MAX_RANGE, Math.max(0, range + delta));
}

/** The stored string for the range preference, and back. Garbage in, the default out. */
export function parseRange(raw: string | null): GradeRange {
  if (raw === "all") return null;
  if (raw === null || !/^\d+$/.test(raw)) return DEFAULT_RANGE;
  return Math.min(MAX_RANGE, Number(raw));
}

export function serializeRange(range: GradeRange): string {
  return range === null ? "all" : String(range);
}

const DAY_MS = 86_400_000;

function localDay(d: Date): number {
  return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / DAY_MS;
}

/**
 * Whole calendar days from `now` to `dueAt`, in the viewer's own time zone:
 * 0 = today, negative = overdue. A naive ISO string (no offset) is read as UTC,
 * which is what the backend stores.
 */
export function daysUntil(dueAt: string, now: Date): number {
  const iso = /[zZ]|[+-]\d\d:\d\d$/.test(dueAt) ? dueAt : `${dueAt}Z`;
  return localDay(new Date(iso)) - localDay(now);
}

/** "2d late", "today", "in 3d". */
export function dueLabel(days: number): string {
  if (days < 0) return t("grade.dueLate", { count: -days });
  if (days === 0) return t("grade.dueToday");
  return t("grade.dueIn", { count: days });
}

/**
 * A row's due tag. Whether it is due TODAY is the server's call (`grade_class`,
 * by the Anki day and its 04:00 rollover); only the distance is counted in the
 * viewer's calendar days. Counting both from the calendar made a row the "now"
 * range had included read "in 1d" between midnight and rollover (Fable F3).
 */
export function dueTag(
  card: Pick<GradePlanCard, "due_at" | "grade_class">,
  now: Date,
): { label: string; over: boolean } {
  const days = daysUntil(card.due_at, now);
  if (card.grade_class === "ahead") return { label: dueLabel(Math.max(1, days)), over: false };
  return { label: dueLabel(Math.min(0, days)), over: true };
}

export function gradeKey(card: Pick<GradePlanCard, "item_id" | "direction">): string {
  return `${card.item_id}:${card.direction}`;
}

/** One part of a drill's prompt beside its English: "+ ganiha" | "earlier today". */
export interface PromptEnglish {
  text: string;
  english: string;
}

/** A line split around what Say it hides: `hidden` is shown blurred until tapped. */
export interface SayLine {
  /** Who says it (the transcript's role), when the line came from the transcript. */
  role: string | null;
  before: string;
  hidden: string;
  after: string;
  /** The English under the line: the card's gloss. */
  english: string;
  /** A drill card's prompt above the line: the worked example (its cue and answer for a
   *  transformation, the sentence before for a substitution), then the new cue. */
  prompt: string[];
  /** A drill's prompt in English (tunatale-h0q3.79), shown with the answer's English: one row
   *  per part that has some, in the front's order, as the note's back draws them. */
  promptEnglish: PromptEnglish[];
  /** An exercise's choice step (tunatale-h0q3.83), drawn in place of before/hidden/after. */
  choice: ChoiceLine | null;
}

/** A choice step on the Say it row: Wolff's list, the sentence split at its blanks, and the
 * picture and who speaks when the exercise has them. */
export interface ChoiceLine {
  choices: string[];
  parts: Drill["parts"];
  also: string;
  who: string;
  picture_url: string | null;
}

function surface(w: WordToken): string {
  return `${w.prefix_punct ?? ""}${w.surface}${w.suffix_punct ?? ""}`;
}

function joinWords(words: WordToken[]): string {
  return words.map(surface).join(" ");
}

/** A line's words as its sentence card spells them (*spelled*, the plan's ``line_spellings``),
 * word for word; as the transcript has them when no card spells the line, or the card's
 * words do not line up one to one with the transcript's (tunatale-sdhu). */
function spelledWords(words: WordToken[], spelled: string | undefined): string[] {
  const shown = spelled?.split(" ");
  return shown?.length === words.length ? shown : words.map(surface);
}

function carrier(card: GradePlanCard): (w: WordToken) => boolean {
  return (w) => w.srs_item_id === card.item_id || w.collocation_span_id === card.item_id;
}

/** The first transcript line carrying *card*'s id: the line a word or phrase row shows. */
function carryingLine(card: GradePlanCard, transcript: TranscriptData | null) {
  return transcript?.dialogue_lines.find((l) => l.words.some(carrier(card))) ?? null;
}

/**
 * The line a word or phrase card sits in: the first transcript line carrying
 * its card id, with that word (or the phrase's whole span) hidden. Null when
 * no line carries it (a card made from elsewhere); the page then shows the
 * card's own text hidden under its gloss.
 */
function lineFor(
  card: GradePlanCard,
  transcript: TranscriptData | null,
  spellings: Record<string, string>,
): SayLine | null {
  const carries = carrier(card);
  const line = carryingLine(card, transcript);
  if (line) {
    const first = line.words.findIndex(carries);
    const words = spelledWords(line.words, spellings[line.sentence ?? joinWords(line.words)]);
    // The first contiguous run only: a phrase's span is one run, and a word
    // that occurs twice in its line hides once, not everything between the two
    // ("Nia mi dinhi kay nia ...", Fable F2 on PR #425).
    let last = first;
    while (last + 1 < line.words.length && carries(line.words[last + 1])) last += 1;
    const before = words.slice(0, first).join(" ");
    const after = words.slice(last + 1).join(" ");
    return {
      role: line.role,
      before: before ? `${before} ` : "",
      hidden: words.slice(first, last + 1).join(" "),
      after: after ? ` ${after}` : "",
      english: card.gloss,
      prompt: [],
      promptEnglish: [],
      choice: null,
    };
  }
  return null;
}

/** How Say it shows one production card. */
type Drill = NonNullable<GradePlanCard["drill"]>;

/** A drill's front as words, the one framing Review's card and the Grade page share: the
 * sentence before (a transformation's worked pair as "cue → answer"), then the new cue as
 * its instruction: "+ cue" to put it into the sentence, "cue → ?" to transform it, the bare
 * cue when there is no sentence before (a question to answer, a statement to judge). */
export function drillFront(d: Drill): { before: string | null; cue: string } {
  const before =
    d.before == null ? null : d.before_cue == null ? d.before : `${d.before_cue} → ${d.before}`;
  let cue = d.cue;
  if (d.kind === "transformation") cue = `${d.cue} → ?`;
  else if (d.kind === "substitution" && d.before != null) cue = `+ ${d.cue}`;
  return { before, cue };
}

/** A drill's prompt parts with their English, as `sentence_note._prompt_english` lists them:
 * a worked pair's cue, the sentence before, then the cue ("+ cue" for a substitution). */
export function drillPromptEnglish(d: Drill): PromptEnglish[] {
  const cue = d.before != null && d.before_cue == null ? `+ ${d.cue}` : d.cue;
  const parts: [string | null, string | null][] = [
    [d.before_cue, d.before_cue_english],
    [d.before, d.before_english],
    [cue, d.cue_english],
  ];
  return parts.flatMap(([text, english]) => (text && english ? [{ text, english }] : []));
}

/** A sentence as a key: letters and digits only, accents and case dropped, so a card's marked
 * spelling (ibílin) and the transcript's plain one (ibilin) name the same line. */
function sentenceKey(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[^\p{L}\p{N}]/gu, "")
    .toLowerCase();
}

export function sayLine(
  card: GradePlanCard,
  transcript: TranscriptData | null,
  spellings: Record<string, string> = {},
): SayLine {
  if (card.drill?.kind === "choice") {
    const d = card.drill;
    const { choices, parts, also, who, picture_url } = d;
    return {
      role: null,
      before: "",
      hidden: d.answer,
      after: "",
      english: d.english,
      prompt: d.cue ? [d.cue] : [],
      promptEnglish: [],
      choice: { choices, parts, also, who, picture_url },
    };
  }
  if (card.drill) {
    const d = card.drill;
    const front = drillFront(d);
    const prompt = front.before == null ? [front.cue] : [front.before, front.cue];
    return {
      role: null,
      before: "",
      hidden: d.answer,
      after: "",
      english: d.english,
      prompt,
      promptEnglish: drillPromptEnglish(d),
      choice: null,
    };
  }
  if (card.kind === "sentence") {
    const start = card.blank_start ?? 0;
    const end = card.blank_end ?? card.text.length;
    return {
      role: null,
      before: card.text.slice(0, start),
      hidden: card.text.slice(start, end),
      after: card.text.slice(end),
      english: card.gloss,
      prompt: card.cue
        ? [card.cue.speaker ? `${card.cue.speaker}: ${card.cue.text}` : card.cue.text]
        : [],
      promptEnglish: [],
      choice: null,
    };
  }
  return (
    lineFor(card, transcript, spellings) ?? {
      role: null,
      before: "",
      hidden: card.text,
      after: "",
      english: card.gloss,
      prompt: [],
      promptEnglish: [],
      choice: null,
    }
  );
}

/** A stretch of text as words to compare: each word's letters and digits, accents and case
 * dropped (Ádto is adto). */
function wordKeys(text: string): string[] {
  return text.split(/\s+/).map(sentenceKey).filter(Boolean);
}

/** Whether *words* holds *run* word for word, in order. */
function holdsRun(words: string[], run: string[]): boolean {
  if (run.length === 0) return false;
  return words.some((_, i) => run.every((w, j) => words[i + j] === w));
}

/** What a Say it row asks and shows: the sentence it asks from (null for a word in no line),
 * the sentences it shows (its line, its cue's), its answer's words, and the words it shows
 * around the blank and in its cue ("" between pieces, so no run spans two of them). Null for a
 * drill. */
interface RowView {
  asks: string | null;
  shows: string[];
  answer: string[];
  visible: string[];
}

function rowView(
  card: GradePlanCard,
  transcript: TranscriptData | null,
  spellings: Record<string, string>,
): RowView | null {
  if (card.drill) return null;
  const line = sayLine(card, transcript, spellings);
  const cue = card.cue?.text ?? "";
  const visible = [...wordKeys(line.before), "", ...wordKeys(line.after), "", ...wordKeys(cue)];
  const answer = wordKeys(line.hidden);
  if (card.kind === "sentence") {
    const asks = sentenceKey(card.text);
    return { asks, shows: cue ? [asks, sentenceKey(cue)] : [asks], answer, visible };
  }
  const carried = carryingLine(card, transcript);
  if (!carried) return { asks: null, shows: [], answer, visible };
  // As the line's sentence card spells it: the transcript's Mister is the card's Místir.
  const plain = carried.sentence ?? joinWords(carried.words);
  const asks = sentenceKey(spellings[plain] ?? plain);
  return { asks, shows: [asks], answer, visible };
}

/** Whether row *a* shows *b*'s answer: *b*'s sentence as *a*'s line or cue, or *b*'s answer
 * word for word in what *a* shows around its blank. */
function gives(a: RowView, b: RowView): boolean {
  return (b.asks !== null && a.shows.includes(b.asks)) || holdsRun(a.visible, b.answer);
}

/**
 * The Say it rows to show today, and how many wait (tunatale-o1ta, owner 2026-12-10, rule A):
 * no shown row shows another's answer. A row waits when a row before it shows the sentence it
 * asks from (as its line or its cue), or its answer word for word ("Ádto [na lang] ko." gives
 * away "[Ádto] na ko."), or the other way round. *rows* come soonest due first, so the most
 * overdue row is the one shown. A waiting row keeps its due date: Review still serves it, and a
 * later day's page shows it.
 */
export function oneRowPerSentence(
  rows: GradePlanCard[],
  transcript: TranscriptData | null,
  spellings: Record<string, string> = {},
): { shown: GradePlanCard[]; held: number } {
  const shown: GradePlanCard[] = [];
  const taken: RowView[] = [];
  let held = 0;
  for (const card of rows) {
    const mine = card.direction === "production" ? rowView(card, transcript, spellings) : null;
    if (mine && taken.some((t) => gives(t, mine) || gives(mine, t))) {
      held += 1;
      continue;
    }
    if (mine) taken.push(mine);
    shown.push(card);
  }
  return { shown, held };
}

/** Whether a Say it row has nothing to recall from but its English: no part of the line and
 * no prompt shows (a scene's opener, a word in no line). Its English is then shown openly
 * (owner, 2026-11-21: "Full sentences need a cue or they're impossible"). */
export function englishIsTheCue(line: SayLine): boolean {
  const shown = line.choice?.parts.some((p) => !p.hidden && p.text.trim() !== "") ?? false;
  return (
    !shown && line.before.trim() === "" && line.after.trim() === "" && line.prompt.length === 0
  );
}

/** The Grade page's link, from a lesson or a review session. */
export function gradeHref(contentId: string, back: string, title: string): string {
  return `/grade/${contentId}?${new URLSearchParams({ back, title })}`;
}

/** The `back` query value, only when it is a path on this site; else home. */
export function safeBack(raw: string | null): string {
  return raw !== null && /^\/(?![/\\])/.test(raw) ? raw : "/";
}
