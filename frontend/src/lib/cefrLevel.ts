import type { EffectiveLevel } from "#lib/api.js";
import { t, type MessageKey } from "#lib/i18n/i18n.svelte.js";

const SOURCES: Record<EffectiveLevel["source"], MessageKey> = {
  override: "level.fromOverride",
  course: "level.fromCourse",
  plan: "level.fromPlan",
  default: "level.fromDefault",
};

/** The level and where it came from: "A2 (auto: Wolff 6)", "B1 (your override)". */
export function levelText({ level, source, label }: EffectiveLevel): string {
  return t(SOURCES[source], { level, label });
}
