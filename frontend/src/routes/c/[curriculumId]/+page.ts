import { api } from "#lib/api.js";
import { reloadInOwningLanguage } from "#lib/languageOwner.js";
import { error } from "@sveltejs/kit";
import { t } from "#lib/i18n/i18n.svelte.js";
import type { PageLoad } from "./$types";

export const ssr = false;

export const load: PageLoad = async ({ params }) => {
  const curriculum = await api.getCurriculum(params.curriculumId).catch(() => null);
  if (!curriculum) {
    // Its language may not be the active one (a link opened from elsewhere).
    await reloadInOwningLanguage((code) => api.getCurriculum(params.curriculumId, code));
    error(404, t("curriculum.notFound"));
  }
  return { curriculum };
};
