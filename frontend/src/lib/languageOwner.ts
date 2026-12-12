// A curriculum (with its lessons and plan) and a review session each live in ONE
// language's database: the backend picks the connection from the X-TT-Language
// header. A link to one opened while another language is active (a note, a
// bookmark, another device) therefore 404s, though the page exists. Their
// loaders call reloadInOwningLanguage before they 404, so such a link switches
// language the way the header selector does, instead of dead-ending.
//
// Both kinds of id are slugs with a hash, so at most one language holds a given
// id, and the first language that answers is the owner.

import { api, LANGUAGE_STORAGE_KEY } from "#lib/api.js";

/** Reads the page's record under the given language; rejects when it holds none. */
export type FetchIn = (languageCode: string) => Promise<unknown>;

/** The configured language, other than the active one, where `fetchIn` succeeds; null if none. */
export async function owningLanguage(fetchIn: FetchIn): Promise<string | null> {
  const active = localStorage.getItem(LANGUAGE_STORAGE_KEY);
  const languages = await api.getLanguages().then(
    (resp) => resp.languages,
    () => [],
  );
  for (const { code } of languages) {
    if (code === active) continue;
    const held = await fetchIn(code).then(
      () => true,
      () => false,
    );
    if (held) return code;
  }
  return null;
}

/**
 * Make the language that holds the page's record active and reload under it;
 * the returned promise then never settles, because the reload replaces the
 * page. Resolves only when no other language holds it, so the caller can 404.
 */
export async function reloadInOwningLanguage(fetchIn: FetchIn): Promise<void> {
  const owner = await owningLanguage(fetchIn);
  if (owner === null) return;
  // A full reload, as LanguageSelector does: the nav badges, UI catalog and
  // stores all belong to the language they were first fetched under.
  localStorage.setItem(LANGUAGE_STORAGE_KEY, owner);
  window.location.reload();
  await new Promise<never>(() => {});
}
