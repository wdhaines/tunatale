import type {
  WordToken,
  ReviewQueueItem,
  SRSItemDetail,
  GradePlan,
  GradePlanCard,
} from "#lib/api.js";

export function makeWordToken(overrides: Partial<WordToken> = {}): WordToken {
  return {
    surface: "zdravo",
    lemma: "zdravo",
    srs_state: "new",
    srs_item_id: null,
    translation: null,
    gloss: null,
    collocation_span_id: null,
    collocation_start: false,
    collocation_srs_state: null,
    collocation_lemma: null,
    collocation_translation: null,
    collocation_progress: null,
    collocation_is_due: false,
    card_type: null,
    active_state: "new",
    active_direction: null,
    is_due: false,
    progress: null,
    inflectable: false,
    inflection_feature: null,
    known_marked: false,
    ...overrides,
  };
}

export function makeReviewQueueItem(overrides: Partial<ReviewQueueItem> = {}): ReviewQueueItem {
  return {
    id: 1,
    text: "banka",
    translation: "bank",
    word_count: 2,
    state: "review",
    due_at: "2026-04-18",
    stability: 5.0,
    difficulty: 4.0,
    reps: 3,
    lapses: 0,
    last_review: "2026-04-10",
    language_code: "sl",
    guid: "guid_1",
    anki_note_id: null,
    image_url: null,
    audio_url: null,
    grammar: "",
    note: "",
    directions: {
      recognition: {
        state: "review",
        due_at: "2026-04-18",
        stability: 5.0,
        difficulty: 4.0,
        reps: 3,
        lapses: 0,
        last_review: "2026-04-10",
        anki_card_id: null,
      },
      production: {
        state: "new",
        due_at: "2026-04-18",
        stability: 1.0,
        difficulty: 5.0,
        reps: 0,
        lapses: 0,
        last_review: null,
        anki_card_id: null,
      },
    },
    direction: "recognition",
    ...overrides,
  };
}

export function makeSRSItemDetail(overrides: Partial<SRSItemDetail> = {}): SRSItemDetail {
  return {
    id: 1,
    text: "banka",
    translation: "bank",
    word_count: 1,
    state: "review",
    due_at: "2026-04-18",
    stability: 5.0,
    difficulty: 4.0,
    reps: 3,
    lapses: 0,
    last_review: "2026-04-10",
    language_code: "sl",
    card_type: "vocab",
    source_sentence: "",
    image_url: "/api/media/banka.jpg",
    audio_url: null,
    audio_redraws: false,
    due_day_level: false,
    grammar: "",
    note: "",
    directions: {
      recognition: {
        state: "review",
        due_at: "2026-04-18",
        stability: 5.0,
        difficulty: 4.0,
        reps: 3,
        lapses: 0,
        last_review: "2026-04-10",
        anki_card_id: null,
      },
      production: {
        state: "new",
        due_at: "2026-04-18",
        stability: 1.0,
        difficulty: 5.0,
        reps: 0,
        lapses: 0,
        last_review: null,
        anki_card_id: null,
      },
    },
    ...overrides,
  };
}

/** A distinct, deterministic collocation id per candidate text.
 *
 * Candidate fixtures used to hardcode one id (`item_id: 42`) on every word
 * row, which was harmless while the commit payload was keyed by TEXT. It is not
 * harmless now: tracked rows are keyed by COLLOCATION ID (bd tunatale-og4d), so
 * two rows sharing an id collapse onto one payload entry and the second silently
 * overwrites the first.
 *
 * A shared 42 was never realistic either — the backend guarantees one row per
 * card (`_lemmas_losing_a_shared_card`, pinned by
 * `test_api_listen_word_word_collision.py::test_no_candidate_id_is_duplicated`),
 * so a real preview cannot repeat an item_id.
 *
 * Stable within a file run, so an assertion can name a card the same way the
 * fixture did: `confirmedWords: [candidateId("prosim")]`.
 */
const _candidateIds = new Map<string, number>();
export function candidateId(text: string): number {
  let id = _candidateIds.get(text);
  if (id === undefined) {
    id = 1000 + _candidateIds.size;
    _candidateIds.set(text, id);
  }
  return id;
}

/** A `due_at` for the card that is due *days* study-days from now.
 *
 * ⚠️ The anchor is the STUDY DAY — the local date of the most recent 04:00
 * LOCAL rollover — not the browser's UTC date, and the difference is a whole
 * calendar day for a third of every day.
 * compares a UTC-dated `due_at` against exactly that local study day, so a seed
 * anchored on `new Date().toISOString()` reads one day HIGH from 20:00 to 04:00
 * local at UTC-4: "today" renders as "1d" and the suite goes red every evening
 * on a tree nobody touched.
 *
 * Measured 2026-09-15: five tests across two files failed at 22:11 EDT and the
 * same commit passed at 04:11 CEST. That control — same code, different wall
 * clock — is the one that tells a seeding bug from a product bug, and it is
 * cheaper than reading either file.
 *
 * The emitted timestamp keeps the 04:00-UTC convention `due_at_rollover_utc`
 * writes, because `dueDays` recovers the due date by flooring it to UTC
 * midnight.
 */
export function studyDayDueAt(days = 0): string {
  const now = new Date();
  const ROLLOVER_HOUR = 4;
  return new Date(
    Date.UTC(
      now.getFullYear(),
      now.getMonth(),
      now.getDate() - (now.getHours() < ROLLOVER_HOUR ? 1 : 0) + days,
      ROLLOVER_HOUR,
      0,
      0,
      0,
    ),
  ).toISOString();
}

export function makeGradePlanCard(overrides: Partial<GradePlanCard> = {}): GradePlanCard {
  return {
    item_id: 1,
    direction: "recognition",
    kind: "word",
    text: "búntag",
    gloss: "morning",
    due_at: "2026-11-14T10:00:00",
    grade_class: "due",
    line_key: null,
    blank_start: null,
    blank_end: null,
    drill: null,
    cue: null,
    ...overrides,
  };
}

export function makeGradePlan(overrides: Partial<GradePlan> = {}): GradePlan {
  return {
    studied: false,
    studied_today: false,
    listen_count: 0,
    last_studied_at: null,
    range_days: 3,
    cards: [],
    later: { recognition: 0, production: 0 },
    waiting_new: 0,
    dialogue: null,
    suggestions: {
      words: [],
      contrast: [],
      drills: [],
      sentences: [],
      sentence_budget: 0,
      budget: { cap: 7, left: 7, used_by: [] },
    },
    line_spellings: {},
    ...overrides,
  };
}

/** A drill's exercise fields, empty: what every non-exercise drill payload carries (tunatale-h0q3.45). */
export const NO_EXERCISE = {
  parts: [] as { text: string; hidden: boolean }[],
  choices: [] as string[],
  also: "",
  who: "",
  where: "",
  picture_url: null as string | null,
  // The prompt's English (tunatale-h0q3.79), none authored: not an exercise field, but every
  // drill fixture spreads this, so they all carry it.
  before_english: "" as string | null,
  before_cue_english: null as string | null,
  cue_english: "",
};

type ItemDrill = NonNullable<GradePlanCard["drill"]>;

type DrillSuggestion = GradePlan["suggestions"]["drills"][number];

/** A drill card a Save would mint, at its first step (tunatale-h0q3.116): a substitution unless overridden. */
export function makeDrillSuggestion({
  drill,
  ...overrides
}: Partial<Omit<DrillSuggestion, "drill">> & { drill?: Partial<ItemDrill> } = {}): DrillSuggestion {
  return {
    key: "sent:test-01:drill-1",
    instruction: "",
    will_create: true,
    turned_off: false,
    ...overrides,
    drill: {
      kind: "substitution",
      step: 1,
      of: 16,
      cue: "hun",
      answer: "Hun er her.",
      english: "She is here.",
      before: "Han er her.",
      before_cue: null,
      ...NO_EXERCISE,
      ...drill,
    },
  };
}

/** A choice step (tunatale-h0q3.83): a fill-in with two blanks, a picture and who speaks.
 * Invented Norwegian; the strings are opaque to the screens. */
export function makeChoiceDrill(overrides: Partial<ItemDrill> = {}): ItemDrill {
  return {
    kind: "choice",
    step: 1,
    of: 3,
    cue: "",
    answer: "Hun er her i dag.",
    english: "She is here today.",
    before: null,
    before_cue: null,
    parts: [
      { text: "Hun", hidden: true },
      { text: " er ", hidden: false },
      { text: "her", hidden: true },
      { text: " i dag.", hidden: false },
    ],
    choices: ["han", "hun", "her", "der"],
    also: "der",
    who: "C → A",
    where: "Bok 1 · exercise IV, item 1 · grammar 1 A 2",
    picture_url: "/api/srs/media/ex-picture.png",
    before_english: null,
    before_cue_english: null,
    cue_english: "",
    ...overrides,
  };
}

/** A question step: the question is the cue, and its whole answer is hidden. */
export function makeQuestionDrill(overrides: Partial<ItemDrill> = {}): ItemDrill {
  return makeChoiceDrill({
    step: 2,
    cue: "Er han her?",
    answer: "Nei.",
    english: "Is he here? No.",
    parts: [{ text: "Nei.", hidden: true }],
    choices: ["nei", "ikke", "ingen"],
    also: "",
    who: "",
    where: "",
    picture_url: null,
    ...overrides,
  });
}
