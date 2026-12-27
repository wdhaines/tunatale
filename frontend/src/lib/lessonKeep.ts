import {
  api,
  type CurriculumSummary,
  type DayProgress,
  type LessonAudio,
  type LessonDetail,
} from "#lib/api.js";
import { HANDS_FREE_SEQUENCE } from "#lib/playback/playbackController.svelte.js";
import {
  dialoguePasses,
  type HandsFreePass,
  handsFreePassesPref,
  lessonPasses,
  PASS_SECTION,
} from "#lib/stores/handsFreePref.svelte.js";
import { hasNamesTracks, roleDue, roleOrder } from "#lib/playback/roleTrack.js";
import { listenedStore } from "#lib/stores/listened.svelte.js";
import { prefetchPrefStore } from "#lib/stores/prefetchPref.svelte.js";
import { takeRoleEnglishPref } from "#lib/stores/takeRoleEnglishPref.svelte.js";
import { mediaTrace } from "#lib/mediaTrace.js";
import { takeRoleNamesPref } from "#lib/stores/takeRoleNamesPref.svelte.js";
import { AUDIO_CACHE, LESSON_CACHE } from "#lib/sw/audio-cache.js";
import { type NetworkInformationLike, prefetchAudioUrls } from "#lib/sw/prefetch.js";

// What a lesson page needs before it can open, kept on the device from the last
// time it opened (tunatale-h0q3.124). The service worker already keeps the
// recordings; without these three answers a hand-off with no network landed on
// "404 Curriculum not found", in silence, for the rest of a drive.
//
// The kept copy is read only when the server gives NO answer. An answer of any
// kind, a 404 included, is the truth.

export interface LessonAnswers {
  curriculum: CurriculumSummary | null;
  lesson: LessonDetail | null;
  audio: LessonAudio | null;
  /** The lesson opened before its audio list had answered: the answer, when it comes. */
  audioLate?: Promise<LessonAudio | null>;
}

/** How long a tap or a hand-off waits for the server before it goes by what is kept: a weak signal hangs, it does not fail. */
export const READY_MS = 5000;
/** How often a hand-off that found no network tries again, should the browser never say it is back. */
export const RETRY_MS = 15000;

/** A gateway answered for a server that is down. */
const noServer = (status: number) => status >= 502 && status <= 504;

/** No server behind the failure: the request never landed, or a gateway answered for a server that is down. */
function unanswered(err: unknown): boolean {
  const { status } = err as { status?: number };
  return status === undefined || noServer(status);
}

const keptAt = (lessonId: string) => `/kept/lesson/${lessonId}`;
const daysAt = (curriculumId: string) => `/kept/days/${curriculumId}`;

/**
 * The course's lessons: the server's list, or the kept one when no answer comes in
 * time; *onLate* is then given the server's, should it still come. Null: neither. An
 * answer that refuses throws.
 */
export async function courseDays(
  curriculumId: string,
  onLate?: (days: DayProgress[]) => void,
): Promise<DayProgress[] | null> {
  let timer!: ReturnType<typeof setTimeout>;
  let tooLate = false;
  const late = new Promise<null>((resolve) => {
    timer = setTimeout(() => {
      tooLate = true;
      resolve(null);
    }, READY_MS);
  });
  const asked = api.getCurriculumProgress(curriculumId).then((days) => {
    void keep(daysAt(curriculumId), days);
    if (tooLate) onLate?.(days);
    return days;
  });
  try {
    const days = await Promise.race([asked, late]);
    if (days) return days;
  } catch (err) {
    if (!unanswered(err)) throw err;
  } finally {
    clearTimeout(timer);
  }
  try {
    const cache = await caches.open(LESSON_CACHE);
    return (await (await cache.match(daysAt(curriculumId)))!.json()) as DayProgress[];
  } catch {
    return null;
  }
}

async function keep(at: string, answer: unknown): Promise<void> {
  try {
    const cache = await caches.open(LESSON_CACHE);
    await cache.put(at, new Response(JSON.stringify(answer)));
  } catch {
    // No Cache Storage, or it is full: the lesson opens, only not without a network.
  }
}

async function kept(curriculumId: string, lessonId: string): Promise<LessonAnswers | null> {
  try {
    const cache = await caches.open(LESSON_CACHE);
    const answers = (await (await cache.match(keptAt(lessonId)))!.json()) as LessonAnswers;
    return answers.curriculum!.id === curriculumId ? answers : null;
  } catch {
    return null; // never kept
  }
}

/** Ask for the three. *all* settles with the last of them; the rest is for a caller that will not wait for it. */
function askEach(curriculumId: string, lessonId: string) {
  let answered = true;
  const orNull = <T>(asked: Promise<T>, onRefused?: () => void) =>
    asked.catch((err: unknown) => {
      if (unanswered(err)) answered = false;
      else onRefused?.();
      return null;
    });
  let refused = false;
  const refuse = () => (refused = true);
  // Together: none depends on another, and one after the other cost a round trip (tunatale-ote1).
  const audio = orNull(api.getLessonAudio(lessonId));
  const page = Promise.all([
    orNull(api.getCurriculum(curriculumId), refuse),
    orNull(api.getLesson(lessonId), refuse),
  ]);
  const all = Promise.all([audio, page]).then(([audio, [curriculum, lesson]]) => {
    const answers: LessonAnswers = { curriculum, lesson, audio };
    if (answered && curriculum && lesson) void keep(keptAt(lessonId), answers);
    return { answers, answered };
  });
  return { audio, page, all, refused: () => refused };
}

const ask = (curriculumId: string, lessonId: string) => askEach(curriculumId, lessonId).all;

// What the hand-off is about to open. Set as it opens, so one called off leaves nothing behind.
let prepared: { lessonId: string; answers: LessonAnswers } | null = null;
export function openWith(lessonId: string, answers: LessonAnswers): void {
  prepared = { lessonId, answers };
}

/**
 * The answers a lesson page opens with: the server's, or the kept ones when it gives none.
 * One that has not come after READY_MS no longer holds the page (tunatale-xnv9.16): the
 * kept copy opens, or, with none, the lesson without its audio, which follows (audioLate).
 * The course and the lesson themselves are waited for: without them there is no page, and
 * saying "not found" would be false.
 */
export async function openLesson(curriculumId: string, lessonId: string): Promise<LessonAnswers> {
  if (prepared?.lessonId === lessonId) {
    const { answers } = prepared;
    prepared = null;
    return answers;
  }
  const asked = askEach(curriculumId, lessonId);
  let timer!: ReturnType<typeof setTimeout>;
  const late = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), READY_MS);
  });
  const inTime = await Promise.race([asked.all, late]);
  clearTimeout(timer);
  if (inTime?.answered) return inTime.answers;
  // The server has said the course or the lesson is gone: a copy of it is not the truth.
  const copy = !inTime && asked.refused() ? null : await kept(curriculumId, lessonId);
  if (inTime) return copy ?? inTime.answers;
  if (copy?.audio) return copy;
  const [curriculum, lesson] = copy ? [copy.curriculum, copy.lesson] : await asked.page;
  return { curriculum, lesson, audio: null, audioLate: asked.audio };
}

/** The passes hands-free will play of the lesson, in order. */
function willPlay(audio: LessonAudio, inDialogueRun: boolean): string[] {
  const types = new Set(audio.sections.map((s) => s.section_type));
  const has = (pass: HandsFreePass) => types.has(PASS_SECTION[pass]);
  const passes = inDialogueRun
    ? dialoguePasses(has)
    : lessonPasses(has("role"), has("role") && types.size === 1);
  const skipped = handsFreePassesPref.forLesson(passes).skippedSections;
  const sequence = inDialogueRun ? passes.map((p) => PASS_SECTION[p]) : HANDS_FREE_SEQUENCE;
  return sequence.filter((type) => types.has(type) && !skipped.includes(type));
}

/** Where the recordings of these passes are. */
function urlsOf(audio: LessonAudio, passes: string[]): string[] {
  const ids = passes.map((type) =>
    type === "take_role"
      ? roleRecording(audio)
      : audio.sections.find((s) => s.section_type === type)!.audio_id,
  );
  return ids.map((id) => api.audioUrl(id));
}

/** All of them; a lesson from before sections had their own recordings has one for everything. */
function allUrls(audio: LessonAudio, inDialogueRun: boolean): string[] {
  const passes = willPlay(audio, inDialogueRun);
  return passes.length > 0 ? urlsOf(audio, passes) : [api.audioUrl(audio.audio_id)];
}

/** The Take a Role recording a study of the lesson opens with, as the player picks it. */
function roleRecording(audio: LessonAudio): string {
  const role = roleDue(audio, roleOrder(audio), listenedStore.count(audio.lesson_id));
  const names = hasNamesTracks(audio) && takeRoleNamesPref.names;
  const parts = audio.sections.filter((s) => s.section_type === "take_role");
  const part = parts.find(
    (s) =>
      s.role === role && !!s.english_cue === takeRoleEnglishPref.englishCue && !!s.names === names,
  );
  return (part ?? parts[0]).audio_id;
}

/** Whether every recording that will play is on the device. */
async function recordingsKept(audio: LessonAudio, inDialogueRun: boolean): Promise<boolean> {
  const cache = await caches.open(AUDIO_CACHE);
  const found = await Promise.all(allUrls(audio, inDialogueRun).map((url) => cache.match(url)));
  return found.every((r) => r !== undefined);
}

const fetchRecordings = (urls: string[]) => prefetchAudioUrls(urls, { caches, fetch: fetchTimed });

/** The worker answers once it has the whole recording, so this is what the link gave on a drive. */
async function fetchTimed(url: string): Promise<Response> {
  const asked = Date.now();
  const answer = await fetch(url);
  const kb = Math.round(Number(answer.headers.get("content-length")) / 1000);
  mediaTrace(`ahead:got kb=${kb} ms=${Date.now() - asked} status=${answer.status}`);
  return answer;
}

// The next lesson last fetched whole: each pass calls downloadAhead again.
let fetchedNext = "";

/**
 * While hands-free plays *audio*'s lesson: fetch the rest of what it will play, then
 * the next lesson and what it will play, so a signal lost on the way stops neither
 * (tunatale-h0q3.125). On mobile data too (owner, 2026-12-22: about 2 MB a dialogue
 * lesson, once), but not when the phone saves data or the Settings switch is off.
 * Never fails: the next pass calls it again.
 */
export async function downloadAhead(
  curriculumId: string,
  audio: LessonAudio,
  inDialogueRun: boolean,
  nextLessonId: string | null,
  pass: string | null,
): Promise<void> {
  const { connection } = navigator as Navigator & { connection?: NetworkInformationLike };
  if (!prefetchPrefStore.enabled || connection?.saveData || !globalThis.caches) return;
  try {
    const urls = allUrls(audio, inDialogueRun);
    // What is behind the learner comes last: on a slow link it held up what they skipped to.
    const here = Math.max(0, willPlay(audio, inDialogueRun).indexOf(pass ?? ""));
    await fetchRecordings(urls.slice(here));
    if (nextLessonId !== null) await fetchNextLesson(curriculumId, nextLessonId, inDialogueRun);
    await fetchRecordings(urls.slice(0, here));
  } catch {
    // No network now.
  }
}

async function fetchNextLesson(
  curriculumId: string,
  lessonId: string,
  inDialogueRun: boolean,
): Promise<void> {
  if (lessonId === fetchedNext) return;
  const { answers, answered } = await ask(curriculumId, lessonId);
  if (!answered) return;
  if (answers.audio) {
    await fetchRecordings(allUrls(answers.audio, inDialogueRun));
    if (!(await recordingsKept(answers.audio, inDialogueRun))) return;
  }
  fetchedNext = lessonId;
}

/**
 * Before a hand-off: the lesson's answers, once it can open AND play; null when *here*
 * says the hand-off is over. An answer is used whenever it lands, however late: only
 * READY_MS without one makes the lesson open from the device, or, when not all of it
 * is there, wait (*onWait*) and ask again, beside what is still on its way.
 */
export async function lessonWhenReady(
  curriculumId: string,
  lessonId: string,
  inDialogueRun: boolean,
  here: () => boolean,
  onWait: () => void,
): Promise<LessonAnswers | null> {
  let answers: LessonAnswers | null = null;
  let land!: () => void;
  const landed = new Promise<void>((resolve) => (land = resolve));
  for (;;) {
    let timer!: ReturnType<typeof setTimeout>;
    const late = new Promise<void>((resolve) => {
      timer = setTimeout(resolve, READY_MS);
    });
    const asked = ask(curriculumId, lessonId).then((got) => {
      if (!got.answered) return;
      answers ??= got.answers;
      land();
    });
    await Promise.race([landed, asked, late]);
    clearTimeout(timer);
    if (!here()) return null;
    if (answers) return answers;
    const onDevice = await kept(curriculumId, lessonId);
    if (onDevice?.audio && (await recordingsKept(onDevice.audio, inDialogueRun)))
      return here() ? onDevice : null;
    if (!here()) return null;
    onWait();
    await Promise.race([landed, networkBack()]);
    if (!here()) return null;
    if (answers) return answers;
  }
}

/**
 * Once the server answers for a recording: true when it is there, false when it is refused,
 * null when *here* says to stop. Asks each time the network may be back, beside a request
 * still on its way: one lost in a dead spot must not hold up the next.
 */
export async function recordingBack(url: string, here: () => boolean): Promise<boolean | null> {
  let there: boolean | null = null;
  let land!: () => void;
  const landed = new Promise<void>((resolve) => (land = resolve));
  for (;;) {
    await Promise.race([landed, networkBack()]);
    if (!here()) return null;
    if (there !== null) return there;
    fetch(url).then(
      (answer) => {
        if (noServer(answer.status)) return;
        there ??= answer.ok;
        land();
      },
      () => {}, // no network yet
    );
  }
}

/** Settles when the browser says it is online again, or after RETRY_MS. */
export function networkBack(): Promise<void> {
  return new Promise((resolve) => {
    const settle = () => {
      clearTimeout(timer);
      window.removeEventListener("online", settle);
      resolve();
    };
    const timer = setTimeout(settle, RETRY_MS);
    window.addEventListener("online", settle);
  });
}
