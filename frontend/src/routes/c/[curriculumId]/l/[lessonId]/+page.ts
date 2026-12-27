import { api } from "#lib/api.js";
import { openLesson } from "#lib/lessonKeep.js";
import { reloadInOwningLanguage } from "#lib/languageOwner.js";
import { error } from "@sveltejs/kit";
import { t } from "#lib/i18n/i18n.svelte.js";
import type { TranscriptData } from "#lib/api.js";
import type { PageLoad } from "./$types";

export const ssr = false;

export const load: PageLoad = async ({ params }) => {
  // The three together, or what the device kept of them when there is no network
  // (tunatale-h0q3.124). No audio never fails the page.
  const { curriculum, lesson, audio, audioLate } = await openLesson(
    params.curriculumId,
    params.lessonId,
  );

  if (!curriculum) {
    // Its language may not be the active one (a link opened from elsewhere).
    await reloadInOwningLanguage((code) => api.getCurriculum(params.curriculumId, code));
    error(404, t("curriculum.notFound"));
  }
  if (!lesson) error(404, t("lesson.notFound"));

  // The transcript runs the (classla) lemmatizer and can take many seconds on a
  // cold backend. Don't block the page load on it — the component fetches it
  // client-side with a loading indicator, so the lesson shell renders at once.
  return {
    curriculum,
    lesson,
    audio,
    // Not awaited: the lesson is open, and its player comes with this (tunatale-xnv9.16).
    ...(audioLate ? { audioLate } : {}),
    transcript: null as TranscriptData | null,
  };
};
