import { api } from "#lib/api.js";
import type { QueueStats } from "#lib/api.js";

/**
 * Shared review-count stats so the nav badge and the /review page can't drift.
 *
 * Before this store the layout kept its own `stats` and only refreshed on
 * focus / sync / mount — so grading on the /review page updated the page's
 * badge but left the nav badge stale until the next focus event. Both now read
 * (and write) the same singleton: any grade refetch updates the nav live.
 */
function createQueueStatsStore() {
  let stats = $state<QueueStats | null>(null);
  let failed = $state(false);
  return {
    get stats() {
      return stats;
    },
    /** The latest refresh failed. With no `stats` either, the counts are unknown. */
    get failed() {
      return failed;
    },
    set(next: QueueStats | null) {
      stats = next;
      failed = false;
    },
    async refresh() {
      try {
        stats = await api.fetchQueueStats();
        failed = false;
      } catch {
        // Keep the last-known counts; with none, the badge says it does not know.
        failed = true;
      }
    },
  };
}

export const queueStatsStore = createQueueStatsStore();
