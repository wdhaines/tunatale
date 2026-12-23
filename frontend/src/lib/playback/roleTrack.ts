import type { LessonAudio } from "#lib/api.js";

// Which Take a Role recording a study plays. Shared by the player and by
// lessonKeep.ts, which fetches that one ahead: a lesson has a recording per
// character, cue form and names setting, and the rest are never heard this time.

/** The characters a lesson has a part for, in the backend's rotation order: most lines first. */
export function roleOrder(audio: LessonAudio): string[] {
  return [
    ...new Set(
      audio.sections
        .filter((s) => s.section_type === "take_role" && s.role)
        .sort((a, b) => a.section_index - b.section_index)
        .map((s) => s.role as string),
    ),
  ];
}

/**
 * The character whose turn it is after *listens* studies of the lesson. A lesson
 * given its Role tracks in place keeps its id, and its earlier studies must not
 * move the first play off the biggest part (tunatale-h0q3.92). Never below 0: a
 * count not hydrated yet reads 0.
 */
export function roleDue(audio: LessonAudio, order: string[], listens: number): string {
  return order[Math.max(0, listens - (audio.role_rotation_offset ?? 0)) % order.length];
}

/** Whether the lesson was rendered with the speakers' names (tunatale-h0q3.92). */
export function hasNamesTracks(audio: LessonAudio): boolean {
  return audio.sections.some((s) => s.section_type === "take_role" && !!s.names);
}
