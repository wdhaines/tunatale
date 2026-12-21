/**
 * Which Reference pages the active language has (tunatale-h0q3.47). The nav shows the
 * Reference tab only when this is non-empty, so a language with none never offers it.
 * Refreshed by the layout whenever the active language changes.
 *
 * Remembered on the device per language (tunatale-xnv9.12), so the tab is in the header
 * from the first paint instead of pushing the row aside when the answer lands.
 */
import { api, LANGUAGE_STORAGE_KEY, type ReferencePage } from "#lib/api.js";

const KEY = "tt-reference-pages";

function remembered(): Record<string, ReferencePage[]> {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "{}");
  } catch {
    return {};
  }
}

function createReferenceStore() {
  let pages = $state<ReferencePage[]>([]);
  let status = $state<"loading" | "loaded" | "failed">("loading");
  let request = 0;

  return {
    get pages(): ReferencePage[] {
      return pages;
    },
    get status(): "loading" | "loaded" | "failed" {
      return status;
    },
    /** What this device last saw for the stored language; asks nothing. */
    recall(): void {
      pages = remembered()[localStorage.getItem(LANGUAGE_STORAGE_KEY) ?? ""] ?? [];
    },
    /**
     * Re-read the language's pages. A failure keeps what is remembered for THIS
     * language (nothing, if it was never seen), never another language's.
     */
    async refresh(code: string): Promise<void> {
      const mine = ++request;
      pages = remembered()[code] ?? [];
      status = "loading";
      try {
        const next = (await api.getReferencePages()).pages;
        if (mine !== request) return;
        pages = next;
        status = "loaded";
        localStorage.setItem(KEY, JSON.stringify({ ...remembered(), [code]: next }));
      } catch {
        if (mine === request) status = "failed";
      }
    },
  };
}

export const referenceStore = createReferenceStore();
