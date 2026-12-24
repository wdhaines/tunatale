/**
 * Who holds `navigator.mediaSession`, a global singleton, right now.
 *
 * On a client-side navigation the incoming page's player inits BEFORE the outgoing
 * one tears down (measured 2026-09-12: the new controller set its metadata and the
 * stale one nulled it 1 ms later, and the car had nothing to display). So teardown
 * is ownership-scoped: only the last to claim the session may clear it.
 */
let owner: symbol | null = null;

export function claimMediaSession(token: symbol): void {
  owner = token;
}

/** Give the session up. False when somebody else has claimed it since: leave it alone. */
export function releaseMediaSession(token: symbol): boolean {
  if (owner !== token) return false;
  owner = null;
  return true;
}
