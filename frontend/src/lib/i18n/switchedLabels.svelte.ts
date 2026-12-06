// Which labels show the target language now (tunatale-xqqz.4). The backend
// computes the set from the learner's cards (GET /api/ui-catalog/switched,
// app/srs/ui_switch.py) and remembers words that reached the line, so the
// frontend only asks again whenever card state may have moved: on language
// load, after any request that changes a card (api.ts's card-state handler:
// a grade, a sync, a reset, a delete), and when the page is shown again.

import { api, setCardStateChangedHandler } from "#lib/api.js";
import { setSwitched, type MessageKey } from "./i18n.svelte";
import { uiPreview } from "./uiPreview.svelte";

let latest = 0;

/** Ask the backend for the switched set; only the newest answer lands, and a failure keeps what is shown. */
export async function refreshSwitched(): Promise<void> {
  if (uiPreview.active) return;
  const mine = ++latest;
  try {
    const { keys } = await api.getUiSwitched();
    if (mine === latest && !uiPreview.active) setSwitched(new Set(keys as MessageKey[]));
  } catch {
    // Keep the labels as they are: a flaky network must not flip them to English.
  }
}

/** Refresh after card changes and on return to the page. Returns the teardown. */
export function startSwitchRefresh(): () => void {
  const onVisible = () => {
    if (document.visibilityState === "visible") void refreshSwitched();
  };
  setCardStateChangedHandler(() => void refreshSwitched());
  document.addEventListener("visibilitychange", onVisible);
  return () => {
    setCardStateChangedHandler(null);
    document.removeEventListener("visibilitychange", onVisible);
  };
}
