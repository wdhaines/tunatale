import { api } from "#lib/api.js";
import type { ActivityEvent } from "#lib/api.js";
import { t } from "#lib/i18n/i18n.svelte.js";

function createLlmActivityStore() {
  let events = $state<ActivityEvent[]>([]);
  let latestSeq = $state(0);
  const MAX_EVENTS = 100;

  const currentLine = $derived.by(() => {
    if (events.length === 0) return "";
    const last = events[events.length - 1];
    if (last.kind === "pipeline") {
      return t("llmActivity.pipelineLine", {
        day: last.day,
        state: last.state,
        message: last.message,
      });
    }
    return t("llmActivity.callLine", {
      provider: last.provider,
      model: last.model,
      status: last.status,
      latency: last.latency_ms,
    });
  });

  return {
    get events() {
      return events;
    },
    get latestSeq() {
      return latestSeq;
    },
    get currentLine() {
      return currentLine;
    },
    async refresh() {
      try {
        const resp = await api.getLlmActivity(latestSeq || undefined);
        if (resp.latest < latestSeq) {
          // Server seq space went backwards (backend restart) — start over,
          // or stale seqs would be filtered out forever.
          events = [];
          latestSeq = 0;
        }
        // Only append genuinely new seqs: a re-sent event would duplicate a
        // key in the keyed {#each} and crash the log component.
        const fresh = resp.events.filter((e) => e.seq > latestSeq);
        if (fresh.length > 0) {
          events = [...events, ...fresh].slice(-MAX_EVENTS);
          latestSeq = resp.latest;
        }
      } catch {
        // silently degrade
      }
    },
    reset() {
      events = [];
      latestSeq = 0;
    },
  };
}

export const llmActivityStore = createLlmActivityStore();
