import { api, type CurriculumSummary, type LessonAudio, type LessonDetail } from "#lib/api.js";
import { HANDS_FREE_SEQUENCE } from "#lib/playback/playbackController.svelte.js";
import {
  dialoguePasses,
  type HandsFreePass,
  handsFreePassesPref,
  lessonPasses,
  PASS_SECTION,
} from "#lib/stores/handsFreePref.svelte.js";
import { AUDIO_CACHE, LESSON_CACHE } from "#lib/sw/audio-cache.js";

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

/** The parts of the lesson that hands-free will play, by section type. */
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

/** Whether every part that will play has a recording on the device. */
async function recordingsKept(audio: LessonAudio, inDialogueRun: boolean): Promise<boolean> {
  const cache = await caches.open(AUDIO_CACHE);
  const has = async (id: string) => (await cache.match(api.audioUrl(id))) !== undefined;
  const parts = willPlay(audio, inDialogueRun);
  // A lesson from before sections had their own recordings has one for everything.
  if (parts.length === 0) return has(audio.audio_id);
  for (const type of parts) {
    // Take a Role has a recording per character, and only the one played is kept.
    const ids = audio.sections.filter((s) => s.section_type === type).map((s) => s.audio_id);
    if (!(await Promise.all(ids.map(has))).includes(true)) return false;
  }
  return true;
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
