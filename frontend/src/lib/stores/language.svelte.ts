// Active L2 language (Phase 5 — simultaneous multi-language). The selected code
// is persisted to localStorage under the same key api.ts reads, so every request
// carries the X-TT-Language header and the backend serves the right per-language
// connection. `options` is populated from GET /api/languages so the selector only
// offers configured languages; single-language deployments just show one.

import { api, LANGUAGE_STORAGE_KEY, type LanguageOption } from "#lib/api.js";
import {
  registerCatalog,
  setLocale,
  type MessageKey,
  type Message,
} from "#lib/i18n/i18n.svelte.js";
import { refreshSwitched } from "#lib/i18n/switchedLabels.svelte.js";

function createLanguageStore() {
  let code = $state<string>("");
  let options = $state<LanguageOption[]>([]);
  // Whether the backend's anki_sync plugin is available (Stage 4 capability
  // gate). Defaults true (fail open) so the Sync button/review badge don't
  // flicker hidden before the first successful /api/languages response, and
  // stay shown if the backend is briefly unreachable.
  let syncAvailable = $state<boolean>(true);

  // The UI catalog of the language now active (design-xqqz2 § 3). Fetched after
  // the code is stored, because api.ts sends that code as X-TT-Language. Only
  // the newest request may land: a slow answer for a language already left
  // would otherwise set its locale over the current one. Any failure is English.
  let catalogRequest = 0;
  async function loadCatalog(): Promise<void> {
    const mine = ++catalogRequest;
    try {
      const catalog = await api.getUiCatalog();
      if (mine !== catalogRequest) return;
      registerCatalog(catalog.locale, catalog.messages as Partial<Record<MessageKey, Message>>);
      setLocale(catalog.locale);
    } catch {
      if (mine === catalogRequest) setLocale("en");
      return;
    }
    // Which of its labels this learner has earned (tunatale-xqqz.4).
    await refreshSwitched();
  }

  async function set(next: string): Promise<void> {
    code = next;
    localStorage.setItem(LANGUAGE_STORAGE_KEY, next);
    await loadCatalog();
  }

  async function init(): Promise<void> {
    const stored = localStorage.getItem(LANGUAGE_STORAGE_KEY);
    try {
      const resp = await api.getLanguages();
      options = resp.languages;
      // Honor a stored choice only if it's still a configured language; else the
      // backend's active language (its default) is the source of truth.
      const codes = resp.languages.map((l) => l.code);
      code = stored && codes.includes(stored) ? stored : resp.active;
      localStorage.setItem(LANGUAGE_STORAGE_KEY, code);
      syncAvailable = resp.sync_available ?? true;
    } catch {
      // Backend unreachable — fall back to the stored choice (or empty → default).
      code = stored ?? "";
      return;
    }
    await loadCatalog();
  }

  return {
    get code(): string {
      return code;
    },
    get options(): LanguageOption[] {
      return options;
    },
    get name(): string {
      return options.find((l) => l.code === code)?.name ?? "";
    },
    get syncAvailable(): boolean {
      return syncAvailable;
    },
    init,
    set,
  };
}

export const languageStore = createLanguageStore();
