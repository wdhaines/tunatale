import { api } from "#lib/api.js";
import { error } from "@sveltejs/kit";
import { t } from "#lib/i18n/i18n.svelte.js";
import type { PageLoad } from "./$types";

export const ssr = false;

export const load: PageLoad = async ({ params }) => {
  const curriculum = await api.getCurriculum(params.curriculumId).catch(() => null);
  if (!curriculum) {
    error(404, t("curriculum.notFound"));
  }
  return { curriculum };
};
