/**
 * TunaTale API client — wraps backend endpoints.
 */

import type { components } from "./api-types";
import { tapHeader, trackRequest, type TapTiming } from "./tapLog";

// ── Schema-derived types (kept in sync via check:api / gen:api) ────────
// Alias generated types so every consumer imports from this module.
// Drift between backend and frontend is caught by svelte-check when the
// generated shape changes and a consumer uses a vanished field.
export type FocusRun = components["schemas"]["FocusRun"];
export type ImageItemResponse = components["schemas"]["ImageItemResponse"];
export type AudioCandidate = components["schemas"]["AudioCandidateResponse"];
export type AudioVerdict = components["schemas"]["AudioVerdictResponse"];
/** What the learner can say was wrong with a word take (tunatale-n4hj). */
export type AudioLabel =
  | "stress"
  | "sound"
  | "twice"
  | "english"
  | "wrong_word"
  | "bad_recording"
  | "other";
export type ClozeSentenceVerdict = components["schemas"]["ClozeSentenceVerdict"];
export type ProposeClozeResponse = components["schemas"]["ProposeClozeResponse"];
export type SetClozeSentenceResponse = components["schemas"]["SetClozeSentenceResponse"];
export type CreateReviewSessionResponse = components["schemas"]["CreateReviewSessionResponse"];
export type RenderEstimate = components["schemas"]["RenderEstimateResponse"];
export type DeleteReviewSessionResponse = components["schemas"]["DeleteReviewSessionResponse"];
// The Reference tab (tunatale-h0q3.47): its page list and the verb chart.
export type ReferencePage = components["schemas"]["ReferencePage"];
export type ReferencePagesResponse = components["schemas"]["ReferencePagesResponse"];
export type VerbChart = components["schemas"]["VerbChartResponse"];
export type VerbChartRow = components["schemas"]["VerbChartRow"];
export type VerbChartCell = components["schemas"]["VerbChartCell"];
export type VerbChartAffix = components["schemas"]["VerbChartAffix"];
export type VerbChartExample = components["schemas"]["VerbChartExample"];
// The Grade page (tunatale-5i1p.3): a lesson's grade plan and its Save.
export type GradePlan = components["schemas"]["GradePlanResponse"];
export type GradePlanCard = components["schemas"]["GradePlanCard"];
export type GradeWordSuggestion = components["schemas"]["GradeWordSuggestion"];
export type GradeRequest = components["schemas"]["GradeRequest"];
export type GradeResponse = components["schemas"]["GradeResponse"];
export type DueCountsResponse = components["schemas"]["DueCountsResponse"];
export type SentenceLinesResponse = components["schemas"]["SentenceLinesResponse"];
export type SentenceLinesSaveResponse = components["schemas"]["SentenceLinesSaveResponse"];

// SSR fetches go straight to the backend (the browser uses the Vite proxy via
// relative URLs). Protocol and port must mirror the proxy target in
// vite.config.ts: HTTPS only when start-dev.sh sets VITE_SSL_ENABLED, port from
// API_PORT (E2E runs the backend on 8001).
const SSR_PROTO = import.meta.env.VITE_SSL_ENABLED === "true" ? "https" : "http";
export const BASE_URL =
  typeof window !== "undefined" ? "" : `${SSR_PROTO}://localhost:${process.env.API_PORT ?? 8000}`;

// localStorage key the language selector writes; read here so every request
// carries the active language (the backend resolves the per-language connection
// from this header). SSR / no selection → no header → backend default language.
export const LANGUAGE_STORAGE_KEY = "tt-language";

function activeLanguageHeader(): Record<string, string> {
  if (typeof localStorage === "undefined") return {};
  const code = localStorage.getItem(LANGUAGE_STORAGE_KEY);
  return code ? { "X-TT-Language": code } : {};
}

// ── Session expiry ────────────────────────────────────────────────────
// A 401 from a data endpoint means the cookie is gone or expired mid-session.
// The API client cannot navigate (it must stay importable outside a SvelteKit
// runtime — `api.test.ts` imports it into bare jsdom), so it reports and the
// layout decides. See `stores/auth.svelte.ts` for the handler that is
// registered here in the app.
let unauthorizedHandler: (() => void) | null = null;

/** Register (or clear, with `null`) the callback fired on a session-expiry 401. */
export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

// A 503 carrying `parked_at` means this instance is parked (tunatale-qyw0):
// TunaTale is live elsewhere and this copy must not be studied on. Reported
// the same way as a 401, for the same reason — the layout decides what to show.
let parkedHandler: ((url: string) => void) | null = null;

/** Register (or clear, with `null`) the callback fired when the API says it is parked. */
export function setParkedHandler(handler: ((url: string) => void) | null): void {
  parkedHandler = handler;
}

// Fired after a request that may change a card's SRS state succeeds: a grade,
// an undo, a sync, a reset, a suspend, a state change or a delete. The UI's
// switched labels recompute from it (tunatale-xqqz.4, i18n/switchedLabels).
let cardStateChangedHandler: (() => void) | null = null;

/** Register (or clear, with `null`) the callback fired after a card-changing request succeeds. */
export function setCardStateChangedHandler(handler: (() => void) | null): void {
  cardStateChangedHandler = handler;
}

async function changesCards<T>(pending: Promise<T>): Promise<T> {
  const result = await pending;
  cardStateChangedHandler?.();
  return result;
}

// `/api/auth/*` is excluded from the handler on purpose: 401 is an ORDINARY
// answer there, not a session expiry. `login` answers 401 for a wrong password
// — treating that as "session expired" would bounce the user off the very
// login page that carries the error message — and `me` answers 401 as its
// plain "no, you are not logged in", which the auth store must interpret
// itself (the backend answers it identically whether the gate is on or off).
const AUTH_PATH_PREFIX = "/api/auth/";

/**
 * Whether this deployment requires a login at all.
 *
 * The frontend cannot infer this from a 401: `GET /api/auth/me` answers 401
 * for an anonymous caller in BOTH flag states, so a dev running with auth
 * off would be redirected to a login page that cannot help them.
 */
export type AuthStatus = components["schemas"]["AuthStatusResponse"];

/**
 * The logged-in user, reduced to what the UI needs.
 *
 * Two schemas carry it — `LoginResponse` (POST /auth/login) and `MeResponse`
 * (GET /auth/me) — and they are identical: `{ email: string }`, required. This
 * is the `MeResponse` alias because it is the "who am I" shape `AuthUser`
 * stands in for; `login()` stays assignable because the two are structurally
 * the same type.
 */
export type AuthUser = components["schemas"]["MeResponse"];

/**
 * The body of POST /auth/invite/redeem: the email the new account was created
 * with. No session is established — see `redeemInvite`.
 */
export type InviteRedeemed = components["schemas"]["InviteRedeemResponse"];

export interface LanguageOption {
  code: string;
  name: string;
}

/**
 * `sync_available` reports whether the optional anki_sync plugin is installed
 * AND settings.sync_enabled is on for this deployment (see backend
 * app/main.py). The generated type makes it REQUIRED: the hand-written copy
 * had it optional so callers could fail open against older backends.
 */
export type LanguagesResponse = components["schemas"]["LanguagesResponse"];
export type UiCatalog = components["schemas"]["UiCatalogResponse"];
export type UiSwitched = components["schemas"]["UiSwitchedResponse"];

export interface DayPlan {
  /**
   * Stable key — addresses the day in URLs and API calls. Deleting a day leaves
   * a permanent gap here (1, 2, 3, 4, 6), so never show it to the learner.
   */
  day: number;
  /** 1-based place in the ordered plan. Contiguous whatever has been deleted; this is what the UI labels. */
  position: number;
  title: string;
  focus: string;
  collocations: string[];
  learning_objective: string;
  story_guidance: string;
  /** "thematic" (a story) or "grammar" (an affix drill with no story). */
  kind: string;
  /** The affix pattern a grammar day drills, e.g. "mo-mi"; empty on a story day. */
  pattern: string;
  /** The book lesson this day belongs to (e.g. "wolff-1"); empty when the plan has no grouping. */
  group: string;
  /** The lesson's heading on the curriculum page, e.g. "Lesson 1"; empty falls back to `group`. */
  group_title: string;
}

export type ProposedBatch = components["schemas"]["ProposedBatch"];

/**
 * NOT an alias: the generated `CurriculumSummary` is a NAME COLLISION, not this
 * type. It is one element of GET /api/curriculum (id/topic/created_at) — what
 * `listCurricula` returns — whereas this is the body of GET
 * /api/curriculum/{id}, whose schema is `GetCurriculumResponse`. Aliasing here
 * drops `days`/`proposed`/`language_code`/`cefr_level` and adds `created_at`.
 * `listCurricula` therefore references the generated type directly.
 */
export interface CurriculumSummary {
  id: string;
  topic: string;
  language_code: string;
  cefr_level: string;
  /** The level in use and its source. Absent only from a copy cached before it existed. */
  effective_level?: EffectiveLevel;
  days: DayPlan[];
  proposed: ProposedBatch | null;
  generation_mode?: "auto" | "manual";
  review_pressure?: ReviewPressure;
}

/** The CEFR level in use, and whether the learner, the course or the plan set it (tunatale-ny9k). */
export type EffectiveLevel = components["schemas"]["EffectiveLevelResponse"];
export type CefrLevel = NonNullable<components["schemas"]["SetCefrLevelRequest"]["override"]>;

/** POST /generate and /plan return a day COUNT, not day objects. */
export interface CurriculumCreated {
  id: string;
  topic: string;
  language_code: string;
  cefr_level?: string;
  days: number;
}

/**
 * NOT an alias: the generated `PlanTurnResponse.proposed` is an untyped bag —
 * `Record<string, unknown> | null`, and not even required — because the backend
 * models the planner's batch loosely. It cannot be assigned to `ProposedBatch`
 * without a cast, and the brief forbids casts. This is the drift: the hand-written
 * type claimed more than the wire guarantees.
 */
export interface PlanTurnResponse {
  reply: string;
  proposed: ProposedBatch | null;
}

/**
 * A prompt pair, for display only — nothing writes it back.
 *
 * Three endpoints return one: the plan turn (`PlanTurnPromptResponse`) and the
 * two story prompts (`GetStoryPromptResponse`, which is the schema of two of
 * the three call sites). Those two are structurally identical — `system_prompt`
 * and `user_prompt`, both required strings — so this is the
 * `GetStoryPromptResponse` alias and the plan-turn call site stays assignable.
 *
 * NOT `GetReviewSessionDraftPromptResponse`: that one also carries
 * `review_words`, and answers GET /api/review-sessions/prompt (the draft prompt
 * for a session that does not exist yet), not either route this type serves.
 */
export type PromptExport = components["schemas"]["GetStoryPromptResponse"];

export interface PlanSource {
  id: string;
  topic: string;
  language_code: string;
  cefr_level: string;
  days: DayPlan[];
}

interface SectionSummary {
  type: string;
  phrase_count: number;
}

export interface LessonSummary {
  id: string;
  title: string;
  sections: SectionSummary[];
}

/** REVIEW is themeless: the learner's decaying vocabulary IS the content. */
export type ContentStrategy = "WIDER" | "DEEPER" | "REVIEW";

/** How hard a generated lesson pushes to reuse vocabulary the learner is
 *  forgetting, at the cost of its theme. Wire values; never shown to a user. */
export type ReviewPressure = "NATURAL" | "BALANCED" | "INSISTENT";
export type Direction = "recognition" | "production";

interface PhraseDetail {
  text: string;
  role: string;
  language_code: string;
  voice_id: string;
}

interface SectionDetail {
  type: string;
  phrases: PhraseDetail[];
}

interface KeyPhrase {
  phrase: string;
  translation: string;
}

export interface LessonDetail {
  id: string;
  day: number;
  title: string;
  language_code: string;
  sections: SectionDetail[];
  key_phrases: KeyPhrase[];
  /** What the generating prompt asked the model to reuse. Empty means
   *  unmeasurable (authored import, or generated before the meter existed),
   *  never "none landed". */
  review_requested?: string[];
  review_used?: string[];
  // How many entries the gloss pass returned. NULLABLE, unlike the two above:
  // a lesson stored before this field existed has never been measured, and
  // reporting that as 0 would tell its reader the glosses are missing when
  // nobody ever looked. The page keys its notice off `=== 0` for that reason.
  gloss_entry_count?: number | null;
  /** What the lesson's affix drill covers. Absent on a lesson with no drill. */
  drill?: LessonDrill | null;
}

export type LessonDrill = components["schemas"]["LessonDrill"];

/** What the reading UI actually needs off a lesson.
 *
 * A REVIEW SESSION satisfies this and is not a LessonDetail: it has no `day`,
 * deliberately (bd tunatale-9p9d). Transcript, TranscriptPlaceholder and
 * buildScenes all take this rather than the full type, so a session reads
 * through the SAME components as a lesson instead of a second, worse copy. */
export type ReadableLesson = Pick<
  LessonDetail,
  "id" | "language_code" | "sections" | "key_phrases" | "drill"
>;

/** One element of GET /curriculum/{id}/progress.
 *  `position` @see DayPlan.position */
export type DayProgress = components["schemas"]["CurriculumProgressEntry"];
/** What a day's lesson holds: its parts and the drills its story authored (tunatale-cs3p). */
export type DayOutline = components["schemas"]["CurriculumDayOutline"];
export type CurriculumDialogue = components["schemas"]["CurriculumDialogue"];

/** The four ratings that grade a card. */
export type GradeRating = "again" | "hard" | "good" | "easy";

export interface WordToken {
  surface: string;
  prefix_punct?: string;
  suffix_punct?: string;
  lemma: string;
  srs_state: string;
  srs_item_id: number | null;
  translation: string | null;
  // The lesson's own in-context gloss, shown before the card's `translation`
  // (see wordGloss). Optional: offline-cached transcripts predate the field.
  gloss?: string | null;
  // The word glossed by its parts, from the language's dictionary ("mo- will + ádto
  // there · go"; tunatale-h0q3.26). Optional: older cached transcripts lack it.
  parts?: string | null;
  // Where the word opens the verb chart (tunatale-h0q3.47): set only beside `parts`, so
  // a name never links. Optional: older cached transcripts lack it.
  chart?: { row: string; affixes: string[]; label: string } | null;
  collocation_span_id: number | null;
  collocation_start: boolean;
  collocation_srs_state: string | null;
  collocation_lemma: string | null;
  collocation_translation: string | null;
  // Optional: present only on collocation-span tokens; null/absent off-span.
  // Optional (not required-with-null like the siblings) to spare ~40 inline test
  // literals — the consumer reads `?? 0`.
  collocation_progress?: number | null;
  // Same optionality rationale: enclosing collocation's active direction is due
  // (gates the phrase popover's grade button — same _DueClock.is_due rule as word is_due).
  collocation_is_due?: boolean;
  card_type: string | null;
  active_state: string;
  active_direction: string | null;
  is_due: boolean;
  progress: number | null;
  inflectable: boolean;
  inflection_feature: string | null;
  known_marked: boolean;
  // Read-ahead: the recognition direction is on the review ramp (learning/review/
  // relearning), regardless of due date. Reading the word counts as a recognition
  // review even when the SRS wouldn't have surfaced it yet. Optional (not
  // required-with-null) so existing test literals need no update.
  recognition_reviewable?: boolean;
  // Recognition-side state and dueness for mastery-line bucketing.
  // None when the word has no recognition direction (untracked, production-only cloze).
  recognition_state?: string | null;
  recognition_is_due?: boolean;
  // True when the recognition memory holds 180+ days (stability) and the card
  // is not due. Rendered as "known" and counted in the known bucket. Optional,
  // same rationale as the siblings.
  well_known?: boolean;
  // Twin rails (bd tunatale-yh47): per-direction mastery bands ("none" |
  // "new" | "learning" | "days" | "weeks" | "months" | "solid" |
  // "suspended") for the reader. understand_* read the recognition direction,
  // produce_* the production direction of the word's OWN card (the exact-surface
  // cloze when one is resolved, else the base). All null for untracked/ignored/
  // unknown words — the dialogue draws no rails for them. Stability present only
  // when the band is a real strength band (days+); KNOWN has no meaningful
  // stability. Optional, same rationale as the siblings.
  // each side's mastery 0–1; bd tunatale-yh47.7
  // Days past due over the active direction's stability; null unless due.
  // Drives the reader's heavier bold for overdue words (bd tunatale-yh47.3).
  overdue_ratio?: number | null;
  // Whole days until the active direction is due; null when it is due or off the
  // review ramp (tunatale-v7c4.1). Optional, same rationale as below.
  due_in_days?: number | null;
  // The word's own PRODUCTION direction is a due review (learning/review/
  // relearning, due today; never NEW). The blur-as-cloze reader blurs on it
  // when its setting is on (bd tunatale-dvdm.3). Optional, same rationale as
  // the siblings.
  production_due?: boolean;
  understand_progress?: number | null;
  produce_progress?: number | null;
  understand_band?: string | null;
  produce_band?: string | null;
  understand_stability?: number | null;
  produce_stability?: number | null;
  // Bands of the enclosing multi-word collocation span's OWN card, present on
  // every span word; null off-span.
  collocation_understand_band?: string | null;
  collocation_produce_band?: string | null;
  // The reader's "Make a production card" (bd tunatale-dvdm.4): "offer" when
  // the dashed produce rail can be filled by the next sync once asked, "asked"
  // once asked and until that sync mints it; null otherwise.
  production_request?: "offer" | "asked" | null;
}

export interface CreateSRSItemRequest {
  text: string;
  language_code: string;
  word_count: number;
  translation?: string;
  source_sentence?: string;
  source_lesson_id?: string;
  source_line_index?: number;
}

export interface DialogueLine {
  role: string;
  // The character saying the line, from the lesson's story; null or absent when
  // the lesson names no one, and the reader shows a letter (tunatale-h0q3.97).
  character?: string | null;
  // The backend always sends this (reconstructed from surfaces); optional here so
  // test fixtures need not restate it. Consumers read it defensively (`?? ''`).
  sentence?: string;
  words: WordToken[];
}

/**
 * NOT an alias: the generated `LessonTranscriptResponse` is stricter than the
 * wire in three ways, so aliasing it costs 130 svelte-check errors across six
 * test files (bd tunatale-ss5q.4).
 *
 *  1. `TranscriptDialogueLine.sentence` is REQUIRED; `DialogueLine.sentence` is
 *     optional, because the backend always sends it (reconstructed from
 *     surfaces) and only the fixtures benefit from leaving it out.
 *  2. `TranscriptWord` requires all 31 of its fields; the local `WordToken`
 *     makes 13 optional so existing test literals need no update — see the
 *     "Optional, same rationale as the siblings" comments on it.
 *  3. `TranscriptWord` has no `collocation_is_due`. The generated docstring
 *     says why: it is computed but never serialized, and the model can only
 *     filter, never invent. Fixtures DO set it, so the local type must allow it.
 *
 * The generated `TranscriptKeyPhrase` is identical to the local `KeyPhrase`,
 * but one of three components matching is not an alias.
 */
export interface TranscriptData {
  lesson_id: string;
  key_phrases: KeyPhrase[];
  dialogue_lines: DialogueLine[];
}

export interface LessonListenRecord {
  lesson_id: string;
  listen_count: number;
  last_listened_at: string;
}

export type ListensResponse = components["schemas"]["ListensResponse"];

export type ImportListensResponse = components["schemas"]["ImportListensResponse"];

export interface SectionAudio {
  audio_id: string;
  section_index: number;
  section_type: string;
  title: string;
  cues?: Cue[] | null;
  // A take_role section's character and cue form (tunatale-h0q3.12); absent on every other section.
  role?: string | null;
  english_cue?: boolean | null;
  /** Whether the narrator names each speaker on this Take a Role track (h0q3.92). */
  names?: boolean | null;
}

export interface CueRef {
  // "drill" is an affix-drill item: an English line and the form after it share
  // one index, so they are one step for the sentence controls. It names nothing
  // in the transcript.
  kind: "line" | "key_phrase" | "narration" | "drill";
  // Absent on narration refs — the backend emits {"kind": "narration"} with no
  // target (see app/audio/cues.py); every other kind carries an index.
  target_index?: number;
}

export interface Cue {
  index: number;
  start_ms: number;
  end_ms: number;
  section_index: number | null;
  section_type: string | null;
  phrase_index: number;
  role: string;
  language_code: string;
  text: string;
  // A drill cue's written spelling, where the lesson has one: what is shown. `text` is what is said.
  written?: string;
  // The English of an instruction the narrator says in the lesson's language (tunatale-h0q3.16).
  english?: string;
  ref: CueRef | null;
}

export interface LessonAudio {
  audio_id: string;
  lesson_id: string;
  sections: SectionAudio[];
  cues?: Cue[] | null;
  /** Studies from before the lesson got its Role tracks, which the rotation skips (h0q3.92). */
  role_rotation_offset?: number;
}

interface DirectionState {
  state: string;
  due_at: string;
  stability: number;
  difficulty: number;
  reps: number;
  lapses: number;
  last_review: string | null;
  anki_card_id: number | null;
  left?: number;
}

export interface SRSItemDetail {
  id: number;
  text: string;
  translation: string;
  word_count?: number;
  state: "new" | "learning" | "review" | "relearning" | "suspended" | "known";
  due_at: string;
  stability: number;
  difficulty: number;
  reps: number;
  lapses: number;
  last_review: string | null;
  language_code: string;
  guid?: string | null;
  anki_note_id?: number | null;
  directions?: {
    // Either side can be null for single-template Anki notetypes (e.g. Basic
    // phonics, ord=0 only) where the matching card doesn't exist.
    recognition: DirectionState | null;
    production: DirectionState | null;
  };
  card_type?: "vocab" | "cloze";
  source_sentence?: string;
  source_sentence_translation?: string;
  image_url?: string | null;
  audio_url?: string | null;
  word_audio_url?: string | null;
  /** Where a word card's audio_url came from: a Forvo recording or the app's voice (tunatale-n4hj). */
  audio_source?: "forvo" | "tts" | string | null;
  /** Whether due_at names a DAY, not an instant: a day-level (re)learning step (Anki's
   *  queue 3, Layer 109). Read by its UTC date, as a review's is (PR #570 review F3). */
  due_day_level?: boolean;
  /** Whether "Sounds wrong?" could draw a different take (tunatale-mtmt): a Forvo clip or a
   *  Gemini take. An Azure re-draw returns the identical clip, so it is false for those. */
  audio_redraws?: boolean;
  grammar?: string;
  /** A contrast card's grid, served with the card; null or absent on every other card. */
  paradigm?: components["schemas"]["ItemParadigm"] | null;
  /** A focus card's two sides as runs of plain and bold text; null or absent on every other card. */
  focus?: components["schemas"]["ItemFocus"] | null;
  /** A lesson line's card (tunatale-h0q3.42): its text is the lesson's line, so the Cards page
   *  offers neither Edit nor the sentence rewrite on it. */
  lesson_line?: boolean;
  /** A drill card's step view (tunatale-5i1p.4): the step its passed steps ask for.
   * `step` counts from 1. Null or absent on every other card. */
  drill?: components["schemas"]["ItemDrill"] | null;
  /** The "TT Sentence" note a sentence, drill or exercise card is (tunatale-h0q3.81): its fields by
   *  name and the card's ord. The Review card renders them through the notetype's own template. */
  sentence_note?: components["schemas"]["SentenceNote"] | null;
  note?: string;
  // Gender/indefinite article (en/ei/et) — rendered as a display-time prefix on
  // the headword (e.g. "en orden"). Empty for non-nouns / languages without it.
  article?: string;
  // Part of speech, present only when the surface is ambiguous across word
  // classes (e.g. "fange" noun vs verb). Empty otherwise.
  pos?: string;
  /** The sentence the card was made from, only where another card shares its
   * spelling: shown under the word on a recognition front (tunatale-p7ak). */
  context_sentence?: string;
  // Rich back-of-card fields sourced from the Anki note (IPA, inflections,
  // examples, dictionary entry…). Each carries pre-sanitized HTML and a tier
  // controlling where it renders on the answer side. Absent/empty for cards
  // without any.
  extras?: BackField[];
}

export interface BackField {
  label: string;
  html: string;
  // "headword" → under the word wherever the card shows it (the Cebuano
  // Handbook spelling); "summary" → always visible on the answer; "details" →
  // collapsed disclosure; "deep" → its own nested disclosure (the verbose
  // dictionary entry).
  // "answer" → under the word on a production back, under the answer on a recognition back.
  tier: "headword" | "answer" | "summary" | "details" | "deep";
}

export interface SRSItemsPage {
  items: SRSItemDetail[];
  total: number;
}

export interface SRSListParams {
  search?: string;
  state?: SRSItemDetail["state"];
  sort?:
    | "text"
    | "translation"
    | "state"
    | "due_at"
    | "fsrs_difficulty"
    | "reps"
    | "lapses"
    | "last_review";
  order?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

export type SRSDue = components["schemas"]["DueCollocationsResponse"];

export type SRSNew = components["schemas"]["NewCollocationsResponse"];

export type SRSStats = components["schemas"]["SrsStatsResponse"];

export type QueueStats = components["schemas"]["QueueStatsResponse"];

export type RateLimitSnapshot = components["schemas"]["RateLimitSnapshot"];

export interface RateLimitLast429 {
  ago_s: number | null;
  retry_in_s: number | null;
}

export type RateLimitStatus = components["schemas"]["RateLimitStatusResponse"];

export type LlmHealthStatus = components["schemas"]["LlmHealthResponse"];

export interface ReviewQueueItem extends SRSItemDetail {
  direction: "recognition" | "production";
}

// ── Pipeline status ───────────────────────────────────────────────────

export interface PipelineDayState {
  day: number;
  /** @see DayPlan.position */
  position: number;
  state: "queued" | "generating" | "rendering" | "ready" | "failed";
  lesson_id: string | null;
  has_audio: boolean;
  error: string | null;
  retryable: boolean | null;
  detail: string | null;
  /**
   * Render progress. All three are null unless `state` is "rendering" — a
   * queued day has no plan yet, a finished one has nothing left to wait for.
   * @see PipelineDayStatus in the generated types
   */
  clips_done?: number | null;
  clips_total?: number | null;
  /** Seconds left, or null while the estimate would be noise. */
  eta_seconds?: number | null;
}

export type PipelineStatus = components["schemas"]["PipelineStatusResponse"];

export interface PipelineRetryResponse {
  status: "queued" | "ready";
}

export type PipelineRegenerateRequest = components["schemas"]["PipelineRegenerateRequest"];

// ── LLM activity ──────────────────────────────────────────────────────

export interface LlmCallEvent {
  seq: number;
  timestamp: number;
  kind: "llm_call";
  provider: string;
  model: string;
  latency_ms: number;
  status: string;
  is_fallback: boolean;
  prompt_preview: string;
  response_preview: string;
  rate_limits: Record<string, unknown> | null;
  reasoning_effort: string | null;
}

export interface PipelineEvent {
  seq: number;
  timestamp: number;
  kind: "pipeline";
  curriculum_id: string;
  day: number;
  state: string;
  message: string;
}

export type ActivityEvent = LlmCallEvent | PipelineEvent;

export interface ActivityResponse {
  latest: number;
  events: ActivityEvent[];
}

// ── Story source / import ──────────────────────────────────────────────

/** `story` stays a bare bag on purpose: it is the raw editable Story-JSON file,
 *  heterogeneous and versioned, and the backend treats it as opaque too (the
 *  generated `LessonSourceResponse` documents the same for its import model). */
export type StorySourceResponse = components["schemas"]["LessonSourceResponse"];

export interface ImportStoryPayload {
  curriculum_id: string;
  day: number;
  story?: Record<string, unknown>;
  raw?: string;
  /** The lesson an edit of its source corrects; absent for a new story (PR #449 review G1). */
  replaces?: string;
}

export type ImportStoryResponse = components["schemas"]["ImportStoryResponse"];

/** `pull_required`/`push_required` are NOT booleans despite the names — they
 *  carry AnkiWeb's proto `ChangesRequired` code, and are null on a leg that
 *  never ran (exactly what a dry run produces). See the generated
 *  `PeerSyncResponse` for the full warning. */
export type PeerSyncResult = components["schemas"]["PeerSyncResponse"];

/** One unrescheduled FSRS preset change, or null. The dismissal is a filter the
 *  server applies, so a dismissed record never reaches the banner as a change. */
export type PresetChange = components["schemas"]["PresetChange"];
export type PresetChangeResult = components["schemas"]["PresetChangeResponse"];

export type ImageCandidate = components["schemas"]["ImageCandidate"];

export type ImageCandidatesResponse = components["schemas"]["ImageCandidatesResponse"];
export type LangeekSenseCandidate = components["schemas"]["LangeekSenseCandidate"];
export type LangeekCandidatesResponse = components["schemas"]["LangeekCandidatesResponse"];
export type PictureBandResponse = components["schemas"]["PictureBandResponse"];
export type PictureBandLines = components["schemas"]["PictureBandLines"];
export type PictureBandPreview = components["schemas"]["PictureBandPreview"];

/**
 * The `Idempotency-Key` header, or nothing at all when there is no key.
 *
 * Spread rather than set conditionally so an absent key cannot become the
 * STRING "undefined" — which the server would accept as a real key and then
 * dedupe every keyless caller against, collapsing unrelated imports into one
 * session. bd tunatale-rwkz.1.
 */
function idempotencyHeader(key?: string): Record<string, string> {
  return key ? { "Idempotency-Key": key } : {};
}

export class TunaTaleAPI {
  private baseUrl: string;

  constructor(baseUrl: string = BASE_URL) {
    this.baseUrl = baseUrl;
  }

  private request<T>(path: string, init?: RequestInit): Promise<T> {
    return trackRequest(this.ask<T>(path, init));
  }

  private async ask<T>(path: string, init?: RequestInit): Promise<T> {
    const method = init?.method ?? "GET";
    const appHeaders = { ...activeLanguageHeader(), ...tapHeader() };
    let res: Response;
    if (Object.keys(appHeaders).length > 0) {
      res = await fetch(`${this.baseUrl}${path}`, {
        ...init,
        headers: {
          ...appHeaders,
          ...(init?.headers as Record<string, string> | undefined),
        },
      });
    } else {
      res = init
        ? await fetch(`${this.baseUrl}${path}`, init)
        : await fetch(`${this.baseUrl}${path}`);
    }
    if (!res.ok) {
      if (res.status === 401 && !path.startsWith(AUTH_PATH_PREFIX)) {
        unauthorizedHandler?.();
      }
      // Surface the server's error detail (FastAPI puts it in body.detail) instead of
      // the bare status line — statusText is empty over HTTP/2, which left sync/other
      // failures showing a useless "METHOD /path:" with no reason.
      let detail = "";
      let rawDetail: unknown;
      try {
        const body = await res.json();
        rawDetail = (body as { detail?: unknown }).detail;
        const parkedAt = (body as { parked_at?: unknown }).parked_at;
        if (res.status === 503 && typeof parkedAt === "string") parkedHandler?.(parkedAt);
        const d = (body as { detail?: unknown }).detail;
        if (typeof d === "string") {
          detail = d;
        } else if (Array.isArray(d)) {
          // FastAPI validation errors (422) put detail as a list of
          // {loc, msg, type} objects — surface "field: message" lines.
          detail = d
            .map((e: { loc?: unknown[]; msg?: string }) => {
              const field = Array.isArray(e.loc) ? String(e.loc[e.loc.length - 1]) : "";
              return field && e.msg ? `${field}: ${e.msg}` : (e.msg ?? "");
            })
            .filter(Boolean)
            .join("; ");
        }
      } catch {
        /* error response body wasn't JSON */
      }
      const err = new Error(
        `${method} ${path}: ${detail || res.statusText || `HTTP ${res.status}`}`,
      );
      const retryAfter = res.headers.get("Retry-After");
      if (retryAfter) (err as Error & { retryAfter?: number }).retryAfter = Number(retryAfter);
      // The status, so a caller can tell a REFUSAL from a FAILURE. Matching on
      // the detail text instead would break the first time the wording changes,
      // and the wording is written for the learner, not for code.
      (err as Error & { status?: number }).status = res.status;
      // The server's detail as sent, for a caller that must tell two refusals with one status apart.
      (err as Error & { detail?: unknown }).detail = rawDetail;
      throw err;
    }
    return res.json();
  }

  async listCurricula(): Promise<components["schemas"]["CurriculumSummary"][]> {
    return this.request("/api/curriculum");
  }

  // ── Review sessions ─────────────────────────────────────────────────
  // Dated, not numbered, and reached by their own path: a review session
  // belongs to no curriculum (bd tunatale-9p9d).

  async listReviewSessions(): Promise<
    Array<{
      id: string;
      language_code: string;
      session_date: string;
      title: string;
      // null means NEVER MEASURED and renders as no readout; [] is a measured
      // zero. Collapsing the two would put "reused 0 of 0" on older sessions.
      review_requested: string[] | null;
      review_used: string[] | null;
    }>
  > {
    const body = await this.request<{
      sessions: Array<{
        id: string;
        language_code: string;
        session_date: string;
        title: string;
        review_requested: string[] | null;
        review_used: string[] | null;
      }>;
    }>("/api/review-sessions");
    return body.sessions;
  }

  /** `languageCode` asks that language's database instead of the active one's
   *  (a session lives in one language: see languageOwner.ts). */
  async getReviewSession(
    id: string,
    languageCode?: string,
  ): Promise<{
    id: string;
    session_date: string;
    title: string;
    language_code: string;
    key_phrases: KeyPhrase[];
    // Same shape as a lesson's, so buildScenes works on it unchanged — the
    // response is a lesson read minus `day`.
    sections: SectionDetail[];
    // Arrays here, not null: this response inherits LessonResponse, where empty
    // means UNMEASURABLE — the same convention the lesson page already reads.
    // The LIST endpoint keeps null/[] distinct; a single read cannot, and a
    // generated session is always measured, so nothing turns on it here.
    review_requested: string[];
    review_used: string[];
    // How many entries the gloss pass returned. NULLABLE, unlike the two above:
    // a session stored before this field existed has never been measured, and
    // reporting that as 0 would tell its reader the glosses are missing when
    // nobody ever looked. The page keys its notice off `=== 0` for that reason.
    gloss_entry_count: number | null;
  }> {
    return languageCode
      ? this.request(`/api/review-sessions/${id}`, { headers: { "X-TT-Language": languageCode } })
      : this.request(`/api/review-sessions/${id}`);
  }

  /**
   * Re-run the gloss pass over a stored session's story, keeping the dialogue.
   *
   * Distinct from `regenerateReviewSession`, deliberately: a rewrite replaces
   * the text, which is not what "my hover translations are missing" asks for.
   */
  async reglossReviewSession(
    id: string,
  ): Promise<{ id: string; gloss_entry_count: number; warnings: string[] }> {
    return this.request(`/api/review-sessions/${id}/regloss`, { method: "POST" });
  }

  /**
   * Re-run the gloss pass over a stored lesson's story, keeping the dialogue
   * and the lesson id — the lesson-page twin of `reglossReviewSession`.
   *
   * Distinct from Regenerate (regenerateDay), deliberately: a rewrite replaces
   * the text, which is not what "my hover translations are missing" asks for.
   */
  async reglossLesson(
    id: string,
  ): Promise<{ id: string; gloss_entry_count: number; warnings: string[] }> {
    return this.request(`/api/story/${id}/regloss`, { method: "POST" });
  }

  async renderReviewSession(id: string): Promise<LessonAudio> {
    return this.request(`/api/review-sessions/${id}/render`, {
      method: "POST",
    });
  }

  // Why this exists: the render outlives the page. Navigating away aborts the
  // fetch but not the work, and a render left in flight must be picked back up
  // when the page is returned to — this is what the page polls on mount.
  async getReviewSessionRenderStatus(
    id: string,
  ): Promise<components["schemas"]["ReviewSessionRenderStatusResponse"]> {
    return this.request(`/api/review-sessions/${id}/render-status`);
  }

  /** The prompt for a session that does not exist yet — costs no generation.
   *
   * `review_words` comes back because nothing server-side remembers what was
   * asked for: the caller holds it and hands it to `createReviewSessionFromPaste`
   * (bd tunatale-jmwb). Losing it between the two calls means the session's
   * coverage line gets measured against a set the learner never saw.
   */
  async getReviewSessionDraftPrompt(): Promise<{
    system_prompt: string;
    user_prompt: string;
    review_words: string[];
  }> {
    return this.request("/api/review-sessions/prompt");
  }

  async createReviewSessionFromPaste(
    raw: string,
    reviewWords: string[],
    idempotencyKey?: string,
  ): Promise<CreateReviewSessionResponse> {
    return this.request("/api/review-sessions/import", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...idempotencyHeader(idempotencyKey),
      },
      body: JSON.stringify({ raw, review_words: reviewWords }),
    });
  }

  async createReviewSession(idempotencyKey?: string): Promise<CreateReviewSessionResponse> {
    return this.request("/api/review-sessions", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...idempotencyHeader(idempotencyKey),
      },
      body: "{}",
    });
  }

  /**
   * Rewrite ONE session's dialogue in place — same id, same date, same URL.
   *
   * Not `createReviewSession()`: that mints a new id and leaves the old session
   * in the dated list, which is a different act from improving this one.
   */
  async regenerateReviewSession(sessionId: string): Promise<CreateReviewSessionResponse> {
    return this.request(`/api/review-sessions/${sessionId}/regenerate`, {
      method: "POST",
    });
  }

  async getReviewSessionPrompt(sessionId: string): Promise<PromptExport> {
    return this.request(`/api/review-sessions/${sessionId}/prompt`);
  }

  async importReviewSession(sessionId: string, raw: string): Promise<CreateReviewSessionResponse> {
    return this.request(`/api/review-sessions/${sessionId}/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw }),
    });
  }

  /** `languageCode` asks that language's database instead of the active one's
   *  (a curriculum lives in one language: see languageOwner.ts). */
  async getCurriculum(id: string, languageCode?: string): Promise<CurriculumSummary> {
    return languageCode
      ? this.request(`/api/curriculum/${id}`, { headers: { "X-TT-Language": languageCode } })
      : this.request(`/api/curriculum/${id}`);
  }

  async getCurriculumProgress(id: string): Promise<DayProgress[]> {
    return this.request(`/api/curriculum/${id}/progress`);
  }

  async getCurriculumOutline(id: string): Promise<DayOutline[]> {
    return this.request(`/api/curriculum/${id}/outline`);
  }

  /** The dialogues a run can play, in course order (tunatale-h0q3.119). */
  async getCurriculumDialogues(id: string): Promise<CurriculumDialogue[]> {
    return this.request(`/api/curriculum/${id}/dialogues`);
  }

  async setDialogueFamiliarity(
    id: string,
    day: number,
    familiarity: CurriculumDialogue["familiarity"],
  ): Promise<components["schemas"]["DialogueFamiliarityResponse"]> {
    return this.request(`/api/curriculum/${id}/dialogues/${day}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ familiarity }),
    });
  }

  async startPlan(topic: string, cefrLevel = "A2"): Promise<CurriculumCreated> {
    return this.request("/api/curriculum/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ topic, cefr_level: cefrLevel }),
    });
  }

  async planTurn(
    id: string,
    message: string,
    batchSize = 5,
    pastedResponse?: string,
  ): Promise<PlanTurnResponse> {
    const body: Record<string, unknown> = { message, batch_size: batchSize };
    if (pastedResponse !== undefined) {
      body.pasted_response = pastedResponse;
    }
    return this.request(`/api/curriculum/${id}/plan/turn`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  async commitPlan(id: string): Promise<{ id: string; days: number }> {
    return this.request(`/api/curriculum/${id}/plan/commit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
  }

  async resetPlanChat(id: string): Promise<{ reply_count_cleared: number }> {
    return this.request(`/api/curriculum/${id}/plan/reset`, { method: "POST" });
  }

  async sendPlanFeedback(
    id: string,
    day: number,
    note: string,
  ): Promise<{ feedback: Array<{ day: number; note: string }> }> {
    return this.request(`/api/curriculum/${id}/plan/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ day, note }),
    });
  }

  async deleteCurriculum(id: string): Promise<{ deleted: string }> {
    return this.request(`/api/curriculum/${id}`, { method: "DELETE" });
  }

  async deleteCurriculumDay(
    id: string,
    day: number,
  ): Promise<{ deleted_day: number; days: number }> {
    return this.request(`/api/curriculum/${id}/days/${day}`, {
      method: "DELETE",
    });
  }

  async deleteReviewSession(sessionId: string): Promise<DeleteReviewSessionResponse> {
    return this.request(`/api/review-sessions/${sessionId}`, { method: "DELETE" });
  }

  async setGenerationMode(id: string, mode: "auto" | "manual"): Promise<{ mode: string }> {
    return this.request(`/api/curriculum/${id}/generation-mode`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
  }

  async setReviewPressure(id: string, pressure: ReviewPressure): Promise<{ pressure: string }> {
    return this.request(`/api/curriculum/${id}/review-pressure`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pressure }),
    });
  }

  async getPlanTurnPrompt(id: string, message: string, batchSize = 5): Promise<PromptExport> {
    return this.request(`/api/curriculum/${id}/plan/turn/prompt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, batch_size: batchSize }),
    });
  }

  async getStoryPrompt(
    curriculumId: string,
    day: number,
    strategy: ContentStrategy = "WIDER",
  ): Promise<PromptExport> {
    const params = new URLSearchParams({ day: String(day), strategy });
    return this.request(`/api/story/prompt?curriculum_id=${curriculumId}&${params}`);
  }

  async getPlanSource(id: string): Promise<PlanSource> {
    return this.request(`/api/curriculum/${id}/source`);
  }

  async importPlan(file: Omit<PlanSource, "id"> & { id?: string }): Promise<CurriculumCreated> {
    return this.request("/api/curriculum/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(file),
    });
  }

  async getLessonByDay(curriculumId: string, day: number): Promise<LessonDetail> {
    return this.request(`/api/curriculum/${curriculumId}/days/${day}/lesson`);
  }

  async getLesson(lessonId: string): Promise<LessonDetail> {
    return this.request(`/api/story/${lessonId}`);
  }

  async renderAudio(lessonId: string): Promise<LessonAudio> {
    // Typed against the route's own schema: this body said content_id from
    // 8a4520c on, and the route answered 422 to every Render Audio click.
    return this.postJson("/api/audio/render", {
      lesson_id: lessonId,
    } satisfies components["schemas"]["RenderAudioRequest"]);
  }

  // Re-render from the tools menu (tunatale-9paa). `null` sections = the whole
  // lesson; the estimate is priced against the server's TTS cache, so a clip
  // that is already cached costs nothing.
  async estimateLessonRerender(
    lessonId: string,
    sectionTypes: string[] | null,
  ): Promise<RenderEstimate> {
    return this.postJson("/api/audio/render-estimate", {
      lesson_id: lessonId,
      section_types: sectionTypes,
    } satisfies components["schemas"]["LessonSectionSelection"]);
  }

  async rerenderLesson(lessonId: string, sectionTypes: string[] | null): Promise<LessonAudio> {
    return this.postJson("/api/audio/rerender", {
      lesson_id: lessonId,
      section_types: sectionTypes,
    } satisfies components["schemas"]["LessonSectionSelection"]);
  }

  async estimateReviewSessionRerender(
    id: string,
    sectionTypes: string[] | null,
  ): Promise<RenderEstimate> {
    return this.postJson(`/api/review-sessions/${id}/render-estimate`, {
      section_types: sectionTypes,
    } satisfies components["schemas"]["SectionSelection"]);
  }

  async rerenderReviewSession(id: string, sectionTypes: string[] | null): Promise<LessonAudio> {
    return this.postJson(`/api/review-sessions/${id}/rerender`, {
      section_types: sectionTypes,
    } satisfies components["schemas"]["SectionSelection"]);
  }

  private postJson<T>(path: string, body: unknown): Promise<T> {
    return this.request(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  audioUrl(audioId: string): string {
    return `${this.baseUrl}/api/audio/${audioId}`;
  }

  audioZipUrl(lessonId: string): string {
    return `${this.baseUrl}/api/audio/lesson/${lessonId}/zip`;
  }

  async getLessonAudio(lessonId: string): Promise<LessonAudio> {
    return this.request(`/api/audio/lesson/${lessonId}`);
  }

  async getSRSDue(): Promise<SRSDue> {
    return this.request("/api/srs/due");
  }

  async getSRSNew(): Promise<SRSNew> {
    return this.request("/api/srs/new");
  }

  async fetchDue(direction: "recognition" | "production" | "any"): Promise<SRSItemDetail[]> {
    const data = await this.request<{ due: SRSItemDetail[] }>(
      `/api/srs/due?direction=${direction}`,
    );
    return data.due;
  }

  async fetchNew(direction: Direction, limit = 20): Promise<SRSItemDetail[]> {
    const data = await this.request<{ new: SRSItemDetail[] }>(
      `/api/srs/new?direction=${direction}&limit=${limit}`,
    );
    return data.new;
  }

  async submitDrill(
    itemId: number,
    direction: "recognition" | "production",
    rating: GradeRating,
    timeMs?: number,
  ): Promise<{ new_due_at: string; new_state: string; left?: number }> {
    return changesCards(
      this.request(`/api/srs/items/${itemId}/direction/${direction}/feedback`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rating,
          time_ms: timeMs,
        }),
      }),
    );
  }

  async undoGrade(
    itemId: number,
    direction: "recognition" | "production",
  ): Promise<{
    status: string;
    restored_state: string;
    restored_due_at: string;
  }> {
    return changesCards(
      this.request(`/api/srs/items/${itemId}/direction/${direction}/undo`, {
        method: "POST",
      }),
    );
  }

  async getSRSStats(): Promise<SRSStats> {
    return this.request("/api/srs/stats");
  }

  async fetchQueueStats(): Promise<QueueStats> {
    return this.request("/api/srs/queue-stats");
  }

  async getLlmHealth(): Promise<LlmHealthStatus> {
    return this.request("/api/llm/health");
  }

  async getRateLimit(): Promise<RateLimitStatus> {
    return this.request("/api/llm/rate-limit");
  }

  async probeRateLimit(): Promise<RateLimitStatus> {
    return this.request("/api/llm/rate-limit/probe", { method: "POST" });
  }

  async getPipeline(curriculumId: string): Promise<PipelineStatus> {
    return this.request(`/api/curriculum/${curriculumId}/pipeline`);
  }

  async retryPipelineDay(curriculumId: string, day: number): Promise<PipelineRetryResponse> {
    return this.request(`/api/curriculum/${curriculumId}/pipeline/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ day }),
    });
  }

  async regenerateDay(
    curriculumId: string,
    day: number,
    strategy: ContentStrategy,
  ): Promise<PipelineRetryResponse> {
    return this.request(`/api/curriculum/${curriculumId}/pipeline/regenerate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ day, strategy }),
    });
  }

  async getStorySource(lessonId: string): Promise<StorySourceResponse> {
    return this.request(`/api/story/${lessonId}/source`);
  }

  async importStory(payload: ImportStoryPayload): Promise<ImportStoryResponse> {
    return this.request("/api/story/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }

  async getLlmActivity(since?: number): Promise<ActivityResponse> {
    const qs = since != null ? `?since=${since}` : "";
    return this.request(`/api/llm/activity${qs}`);
  }

  async fetchReviewQueue(
    opts: { sessionStart?: boolean } = {},
  ): Promise<{ queue: ReviewQueueItem[] }> {
    const path = opts.sessionStart
      ? "/api/srs/review-queue?session_start=1"
      : "/api/srs/review-queue";
    return this.request(path);
  }

  async getListens(): Promise<ListensResponse> {
    return this.request("/api/srs/listens");
  }

  /** The active language's Reference pages; empty when it has none (the tab hides). */
  async getReferencePages(): Promise<ReferencePagesResponse> {
    return this.request("/api/reference");
  }

  /** The active language's verb chart; a 404 (rejects) when it has none. */
  async getVerbChart(): Promise<VerbChart> {
    return this.request("/api/reference/verb-chart");
  }

  async importListens(lessonIds: string[], languageCode?: string): Promise<ImportListensResponse> {
    return this.request("/api/srs/listens/import", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(languageCode ? { "X-TT-Language": languageCode } : {}),
      },
      body: JSON.stringify({ lesson_ids: lessonIds }),
    });
  }

  /** The Grade page's rows: the lesson's cards gradable now, due within
   *  `rangeDays` of today (null = every gradable row), plus what a Save adds. */
  async getGradePlan(contentId: string, rangeDays: number | null): Promise<GradePlan> {
    const qs = rangeDays === null ? "" : `?range_days=${rangeDays}`;
    return this.request(`/api/srs/content/${contentId}/grade-plan${qs}`);
  }

  /** The lesson list's badges: per lesson, how many rows its Grade page shows
   *  for `rangeDays` (null = every gradable row). Unknown ids are left out. */
  async getDueCounts(
    contentIds: string[],
    rangeDays: number | null,
  ): Promise<Record<string, number>> {
    const qs = new URLSearchParams(contentIds.map((id) => ["content_id", id]));
    if (rangeDays !== null) qs.set("range_days", String(rangeDays));
    const r: DueCountsResponse = await this.request(`/api/srs/due-counts?${qs}`);
    return r.counts;
  }

  /** Save the Grade page. Explicit only: a card not named is untouched. A 409
   *  means the plan was stale (refetch it); the error carries `.status`. */
  async saveGrades(contentId: string, body: Partial<GradeRequest>): Promise<GradeResponse> {
    return changesCards(
      this.request(`/api/srs/content/${contentId}/grade`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
    );
  }

  /** Read's Cloze…: the lesson's lines, as Grade's New cards lists them (tunatale-h0q3.69). */
  async getSentenceLines(contentId: string): Promise<SentenceLinesResponse> {
    return this.request(`/api/srs/content/${contentId}/sentence-lines`);
  }

  /** Save Read's line edits: Grade's sentence sequence, never a study mark. A refusal carries `.status`/`.detail`. */
  async saveSentenceLines(
    contentId: string,
    edits: GradeRequest["sentence_edits"],
  ): Promise<SentenceLinesSaveResponse> {
    return this.request(`/api/srs/content/${contentId}/sentence-lines`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ edits }),
    });
  }

  /** The transcript for a lesson OR a review session — one route resolves both
   *  (ContentStore.get_readable_content). */
  async getTranscript(contentId: string): Promise<TranscriptData> {
    return this.request(`/api/srs/content/${contentId}/transcript`);
  }

  async createSRSItem(payload: CreateSRSItemRequest): Promise<SRSItemDetail> {
    return this.request("/api/srs/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }

  async listSRSItems(params: SRSListParams = {}): Promise<SRSItemsPage> {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined) qs.set(k, String(v));
    }
    const query = qs.toString() ? `?${qs.toString()}` : "";
    return this.request(`/api/srs/items${query}`);
  }

  async updateSRSItem(
    id: number,
    fields: { text: string; translation: string },
  ): Promise<SRSItemDetail> {
    return this.request(`/api/srs/items/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    });
  }

  async deleteSRSItem(id: number): Promise<{ status: string }> {
    return changesCards(this.request(`/api/srs/items/${id}`, { method: "DELETE" }));
  }

  async bulkDeleteSRSItems(ids: number[]): Promise<{ deleted: number }> {
    return changesCards(
      this.request("/api/srs/items/bulk-delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids }),
      }),
    );
  }

  /** Offer a replacement cloze sentence, so a human can compare before deciding.
   *
   * ⚠️ WRITES NOTHING (tunatale-keb0). `candidate` is null when the generator
   * produced nothing usable — a real outcome on a rate-limited free tier, and
   * one the caller must report rather than render as an empty suggestion.
   * `recommended` labels the default; it does not gate the write.
   */
  async proposeClozeSentence(id: number): Promise<ProposeClozeResponse> {
    return this.request(`/api/srs/items/${id}/cloze/propose`, { method: "POST" });
  }

  /** Store the cloze sentence the human accepted or typed (tunatale-keb0).
   *
   * Takes a sentence with or without `{{c1::…}}`; the server wraps a plain one.
   * The stored English and the sentence audio are regenerated alongside it, so
   * the card's parts never describe different sentences. The Anki note is
   * rewritten by the next sync, not by this call.
   */
  async setClozeSentence(id: number, sentence: string): Promise<SetClozeSentenceResponse> {
    return this.request(`/api/srs/items/${id}/cloze/sentence`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sentence }),
    });
  }

  async resetSRSItem(id: number): Promise<SRSItemDetail> {
    return changesCards(this.request(`/api/srs/items/${id}/reset`, { method: "POST" }));
  }

  async suspendSRSItem(
    id: number,
    suspended: boolean,
    direction?: Direction,
  ): Promise<SRSItemDetail> {
    return changesCards(
      this.request(`/api/srs/items/${id}/suspend`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ suspended, ...(direction ? { direction } : {}) }),
      }),
    );
  }

  // Ask for a word's production card; a sync mints it and brings the word forward (bd tunatale-dvdm.4).
  async requestProduction(id: number): Promise<{ status: "requested" | "already_requested" }> {
    return this.request(`/api/srs/items/${id}/request-production`, { method: "POST" });
  }

  async restoreKnown(id: number): Promise<SRSItemDetail> {
    return changesCards(
      this.request(`/api/srs/items/${id}/restore-known`, {
        method: "POST",
      }),
    );
  }

  async setSRSItemState(id: number, state: string): Promise<SRSItemDetail> {
    return changesCards(
      this.request(`/api/srs/items/${id}/state`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ state }),
      }),
    );
  }

  async translateTerm(text: string, language_code: string): Promise<{ translation: string }> {
    return this.request("/api/srs/translate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, language_code }),
    });
  }

  async untrackSRSItem(
    id: number,
  ): Promise<{ action: "deleted" } | { action: "suspended"; item: SRSItemDetail }> {
    return this.request(`/api/srs/items/${id}/untrack`, { method: "POST" });
  }

  async createInflectionCloze(body: {
    surface: string;
    lemma: string;
    feature: string;
    sentence: string;
    language_code: string;
    lesson_id?: string;
    translation?: string;
  }): Promise<{ id: number; was_created: boolean; item: SRSItemDetail }> {
    return this.request("/api/srs/inflection-clozes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  async createBaseCard(body: {
    surface: string;
    lemma: string;
    sentence: string;
    language_code: string;
    translation?: string;
    lesson_id?: string;
    /** Record the first Good too, so the card is learning when this answers. */
    start?: boolean;
  }): Promise<{ id: number; was_created: boolean; item: SRSItemDetail }> {
    const pending = this.request<{ id: number; was_created: boolean; item: SRSItemDetail }>(
      "/api/srs/items/base",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    );
    return body.start ? changesCards(pending) : pending;
  }

  /** A second card for a spelling's other meaning (bd tunatale-ceuc): `item_id`
   * is the card the word resolved to, `translation` the lesson's gloss. */
  async createSenseCard(body: {
    item_id: number;
    surface: string;
    sentence: string;
    language_code: string;
    translation: string;
  }): Promise<{ id: number; was_created: boolean; item: SRSItemDetail }> {
    return this.request("/api/srs/items/sense", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  async ignoreLemma(lemma: string, language_code: string): Promise<{ status: string }> {
    return this.request("/api/srs/ignored-lemmas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lemma, language_code }),
    });
  }

  async unignoreLemma(lemma: string, language_code: string): Promise<{ status: string }> {
    return this.request(
      `/api/srs/ignored-lemmas?lemma=${encodeURIComponent(lemma)}&language_code=${encodeURIComponent(language_code)}`,
      { method: "DELETE" },
    );
  }

  async peerSync(dryRun = false): Promise<PeerSyncResult> {
    const pending = this.request<PeerSyncResult>(`/api/anki/peer-sync?dry_run=${dryRun}`, {
      method: "POST",
    });
    return dryRun ? pending : changesCards(pending);
  }

  /** The preset change the sync found and Anki did not reschedule, or null. */
  async getPresetChange(): Promise<PresetChangeResult> {
    return this.request("/api/anki/preset-change");
  }

  async dismissPresetChange(): Promise<PresetChangeResult> {
    return this.request("/api/anki/preset-change/dismiss", { method: "POST" });
  }

  async getLanguages(): Promise<LanguagesResponse> {
    return this.request("/api/languages");
  }

  /** The active language's UI labels (tunatale-xqqz.2); empty for a language with none. */
  async getUiCatalog(): Promise<UiCatalog> {
    return this.request("/api/ui-catalog");
  }

  /** The label keys whose words the learner knows (tunatale-xqqz.4). */
  async getUiSwitched(): Promise<UiSwitched> {
    return this.request("/api/ui-catalog/switched");
  }

  async fetchImageCandidates(id: number, query?: string): Promise<ImageCandidatesResponse> {
    const qs = query ? `?q=${encodeURIComponent(query)}` : "";
    return this.request(`/api/srs/items/${id}/image/candidates${qs}`);
  }

  async fetchLangeekCandidates(id: number, query?: string): Promise<LangeekCandidatesResponse> {
    const qs = query ? `?q=${encodeURIComponent(query)}` : "";
    return this.request(`/api/srs/items/${id}/image/langeek${qs}`);
  }

  /**
   * Set a card's picture from a URL. A picture another card shows is refused
   * with 409 detail `{code: "picture_shown", shared_with}` unless `sameMeaning`
   * (tunatale-fau0.5): then it is shared and one production card suspended.
   */
  async setItemImageFromUrl(
    id: number,
    url: string,
    sameMeaning = false,
  ): Promise<ImageItemResponse> {
    return this.request(`/api/srs/items/${id}/image${sameMeaning ? "?same_meaning=true" : ""}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
  }

  /** Upload a card's picture; a shared picture is refused or shared as for {@link setItemImageFromUrl}. */
  async uploadItemImage(id: number, file: File, sameMeaning = false): Promise<ImageItemResponse> {
    const form = new FormData();
    form.append("file", file);
    return this.request(
      `/api/srs/items/${id}/image/upload${sameMeaning ? "?same_meaning=true" : ""}`,
      {
        method: "PUT",
        body: form,
      },
    );
  }

  /**
   * Hand over the timed taps (tapLog.ts). Its own fetch, not `request`: a send that fails is
   * dropped, and must neither show, nor sign anyone out, nor be timed itself.
   */
  sendTapLog(taps: TapTiming[]): void {
    void fetch(`${this.baseUrl}/api/tap-log`, {
      method: "POST",
      headers: { ...activeLanguageHeader(), "Content-Type": "application/json" },
      body: JSON.stringify({ taps }),
      // The page may be going away.
      keepalive: true,
    }).catch(() => {});
  }

  /** The active language's level now, and where it came from. */
  async getCefrLevel(): Promise<EffectiveLevel> {
    return this.request("/api/cefr-level");
  }

  /** Set the active language's level; `null` follows the course again. */
  async setCefrLevel(override: CefrLevel | null): Promise<EffectiveLevel> {
    return this.request("/api/cefr-level", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ override }),
    });
  }

  /** Send the phone's media-button log to the server; returns how many lines it kept. */
  async sendMediaTrace(source: string, lines: string[]): Promise<number> {
    const body = await this.request<components["schemas"]["MediaTraceResponse"]>(
      "/api/media-trace",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source, lines }),
      },
    );
    return body.accepted;
  }

  /** Save what the learner heard wrong in a word card's take. `previousReportId` labels the take that report drew instead. */
  async reportAudio(
    id: number,
    labels: { letters: number[]; what: AudioLabel[]; heard: string },
    previousReportId: number | null = null,
  ): Promise<number> {
    const body = await this.request<components["schemas"]["AudioReportCreatedResponse"]>(
      `/api/srs/items/${id}/audio-reports`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...labels, previous_report_id: previousReportId }),
      },
    );
    return body.id;
  }

  /** Draw a new take for a report. A 409 with detail `no_other_speaker`: Forvo has nobody else for the word. */
  async drawAudioTake(reportId: number, source: "tts" | "forvo"): Promise<AudioCandidate> {
    return this.request(`/api/srs/audio-reports/${reportId}/draw`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source }),
    });
  }

  /** The learner's call on the drawn take; `keep_new` puts it on the card. */
  async decideAudioTake(
    reportId: number,
    verdict: "keep_new" | "keep_old" | "again",
  ): Promise<AudioVerdict> {
    return this.request(`/api/srs/audio-reports/${reportId}/verdict`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ verdict }),
    });
  }

  /** The sentence band under a card's picture, and lines its dictionary examples give (tunatale-fau0.7). */
  async getPictureBand(id: number): Promise<PictureBandResponse> {
    return this.request(`/api/srs/items/${id}/image/band`);
  }

  /** The card's examples shortened or reworded by the model: one call, on the learner's tap. */
  async adaptPictureBand(id: number): Promise<PictureBandLines> {
    return this.request(`/api/srs/items/${id}/image/band/adapt`, { method: "POST" });
  }

  /** The picture as the card front would show it with `line`, or what is wrong with the line. */
  async previewPictureBand(id: number, line: string): Promise<PictureBandPreview> {
    return this.request(`/api/srs/items/${id}/image/band/preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ line }),
    });
  }

  async setPictureBand(id: number, line: string): Promise<ImageItemResponse> {
    return this.request(`/api/srs/items/${id}/image/band`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ line }),
    });
  }

  async removePictureBand(id: number): Promise<ImageItemResponse> {
    return this.request(`/api/srs/items/${id}/image/band`, { method: "DELETE" });
  }

  async removeItemImage(id: number): Promise<SRSItemDetail> {
    return this.request(`/api/srs/items/${id}/image`, { method: "DELETE" });
  }

  /** Whether this deployment requires a login. Unauthenticated by design. */
  async getAuthStatus(): Promise<AuthStatus> {
    return this.request("/api/auth/status");
  }

  /**
   * Exchange credentials for a session cookie.
   *
   * The token is never visible to JS — the backend sets an HttpOnly cookie and
   * the response body carries only the email. There is deliberately nothing to
   * store here.
   */
  async login(email: string, password: string): Promise<AuthUser> {
    return this.request("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });
  }

  /**
   * Redeem a single-use invite token for an account.
   *
   * Unauthenticated, like `login`: the token IS the credential. The backend
   * sets no cookie and creates no session here — redeeming only brings the
   * identity into existence, and the person signs in through `/api/auth/login`
   * afterwards.
   */
  async redeemInvite(token: string, email: string, password: string): Promise<InviteRedeemed> {
    return this.request("/api/auth/invite/redeem", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token, email, password }),
    });
  }

  async logout(): Promise<{ status: string }> {
    return this.request("/api/auth/logout", { method: "POST" });
  }

  /** The current user, or a 401 rejection when there is no live session. */
  async getMe(): Promise<AuthUser> {
    return this.request("/api/auth/me");
  }
}

export const api = new TunaTaleAPI();
