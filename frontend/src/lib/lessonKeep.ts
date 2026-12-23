import { api, type CurriculumSummary, type LessonAudio, type LessonDetail } from "#lib/api.js";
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
}

/** How long a hand-off waits for the server before it goes by what is kept: a weak signal hangs, it does not fail. */
export const READY_MS = 5000;
/** How often a hand-off that found no network tries again, should the browser never say it is back. */
export const RETRY_MS = 15000;

/** No server behind the failure: the request never landed, or a gateway answered for a server that is down. */
function unanswered(err: unknown): boolean {
  const { status } = err as { status?: number };
  return status === undefined || (status >= 502 && status <= 504);
}

const keptAt = (lessonId: string) => `/kept/lesson/${lessonId}`;

async function keep(answers: LessonAnswers, lessonId: string): Promise<void> {
  try {
    const cache = await caches.open(LESSON_CACHE);
    await cache.put(keptAt(lessonId), new Response(JSON.stringify(answers)));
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

async function ask(curriculumId: string, lessonId: string) {
  let answered = true;
  const orNull = <T>(asked: Promise<T>) =>
    asked.catch((err: unknown) => {
      if (unanswered(err)) answered = false;
      return null;
    });
  // Together: none depends on another, and one after the other cost a round trip (tunatale-ote1).
  const [audio, curriculum, lesson] = await Promise.all([
    orNull(api.getLessonAudio(lessonId)),
    orNull(api.getCurriculum(curriculumId)),
    orNull(api.getLesson(lessonId)),
  ]);
  const answers: LessonAnswers = { curriculum, lesson, audio };
  if (answered && curriculum && lesson) void keep(answers, lessonId);
  return { answers, answered };
}

// What prepareLesson just fetched, for the page it is about to open.
let prepared: { lessonId: string; answers: LessonAnswers } | null = null;

/** The answers a lesson page opens with: the server's, or the kept ones when it gives none. */
export async function openLesson(curriculumId: string, lessonId: string): Promise<LessonAnswers> {
  if (prepared?.lessonId === lessonId) {
    const { answers } = prepared;
    prepared = null;
    return answers;
  }
  const { answers, answered } = await ask(curriculumId, lessonId);
  return answered ? answers : ((await kept(curriculumId, lessonId)) ?? answers);
}

/** The recordings hands-free will play of the lesson, in order. */
function willPlay(audio: LessonAudio, inDialogueRun: boolean): string[] {
  const types = new Set(audio.sections.map((s) => s.section_type));
  const has = (pass: HandsFreePass) => types.has(PASS_SECTION[pass]);
  const passes = inDialogueRun
    ? dialoguePasses(has)
    : lessonPasses(has("role"), has("role") && types.size === 1);
  const skipped = handsFreePassesPref.forLesson(passes).skippedSections;
  const sequence = inDialogueRun ? passes.map((p) => PASS_SECTION[p]) : HANDS_FREE_SEQUENCE;
  const ids = sequence
    .filter((type) => types.has(type) && !skipped.includes(type))
    .map((type) =>
      type === "take_role"
        ? roleRecording(audio)
        : audio.sections.find((s) => s.section_type === type)!.audio_id,
    );
  // A lesson from before sections had their own recordings has one for everything.
  return ids.length > 0 ? ids : [audio.audio_id];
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
  const found = await Promise.all(
    willPlay(audio, inDialogueRun).map((id) => cache.match(api.audioUrl(id))),
  );
  return found.every((r) => r !== undefined);
}

const fetchRecordings = (audio: LessonAudio, inDialogueRun: boolean) =>
  prefetchAudioUrls(
    willPlay(audio, inDialogueRun).map((id) => api.audioUrl(id)),
    { caches, fetch: (url) => fetch(url) },
  );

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
): Promise<void> {
  const { connection } = navigator as Navigator & { connection?: NetworkInformationLike };
  if (!prefetchPrefStore.enabled || connection?.saveData || !globalThis.caches) return;
  try {
    await fetchRecordings(audio, inDialogueRun);
    if (nextLessonId === null || nextLessonId === fetchedNext) return;
    const { answers, answered } = await ask(curriculumId, nextLessonId);
    if (!answered) return;
    if (answers.audio) await fetchRecordings(answers.audio, inDialogueRun);
    fetchedNext = nextLessonId;
  } catch {
    // No network now.
  }
}

/**
 * Before a hand-off: whether the lesson can open AND play. The page that opens next
 * takes the answers from here. False: no network, and not all of it is on the device.
 */
export async function prepareLesson(
  curriculumId: string,
  lessonId: string,
  inDialogueRun: boolean,
): Promise<boolean> {
  let timer!: ReturnType<typeof setTimeout>;
  const late = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), READY_MS);
  });
  const asked = await Promise.race([ask(curriculumId, lessonId), late]);
  clearTimeout(timer);
  if (asked?.answered) {
    prepared = { lessonId, answers: asked.answers };
    return true;
  }
  const answers = await kept(curriculumId, lessonId);
  if (!answers?.audio || !(await recordingsKept(answers.audio, inDialogueRun))) return false;
  prepared = { lessonId, answers };
  return true;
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
