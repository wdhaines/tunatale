import { api } from "#lib/api.js";
import { reloadInOwningLanguage } from "#lib/languageOwner.js";
import { error } from "@sveltejs/kit";
import { t } from "#lib/i18n/i18n.svelte.js";
import type { TranscriptData } from "#lib/api.js";
import type { PageLoad } from "./$types";

export const ssr = false;

export const load: PageLoad = async ({ params }) => {
  // Asked for first, alongside the other two: it depends on neither, and
  // waiting for them cost a round trip plus its own server time on every open
  // (tunatale-ote1). A failure means no audio, never a failed page.
  const audio = api.getLessonAudio(params.lessonId).catch(() => null);
  const [curriculum, lesson] = await Promise.all([
    api.getCurriculum(params.curriculumId).catch(() => null),
    api.getLesson(params.lessonId).catch(() => null),
  ]);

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
    audio: await audio,
    transcript: null as TranscriptData | null,
  };
};
