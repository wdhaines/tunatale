// A dialogue speaker's label on the Dialogue and Role tabs (tunatale-h0q3.101).
// A described speaker ("The driver") is a UI label: its English is the lesson's
// own label, so the key is found by that text among the speaker.* keys, and t()
// switches it to the target language once its words are known (owner 12-10,
// option A). A proper name has no key and is shown as the lesson wrote it.

import { en } from "./en";
import { t, type MessageKey } from "./i18n.svelte";

const BY_ENGLISH = new Map<string, MessageKey>(
  Object.entries(en)
    .filter(([key]) => key.startsWith("speaker."))
    .map(([key, english]) => [english as string, key as MessageKey]),
);

export function speakerLabel(character: string): string {
  const key = BY_ENGLISH.get(character);
  return key === undefined ? character : t(key);
}
