/**
 * Times the wait after a tap, for the server's timing log (tunatale-xnv9.7).
 *
 * WHY. The server cannot say how long the learner waited: it does not know when they tapped,
 * and one screen is several requests. Here a tap that opens a screen or grades a card is timed
 * from the finger landing until the screen has what it asked for. Its id goes out on those
 * requests (`X-TT-Tap`), so `python -m app.timing_log` can split the wait into server and rest.
 *
 * WHAT ENDS A WAIT. The page change is over and no request the tap caused is still out, for
 * QUIET_MS. A page asks for more as its first answers land, so one quiet moment is not enough;
 * the wait itself is measured to the last answer, not to the end of the quiet.
 *
 * THE FREEZE (tunatale-xnv9.22). The longest time the page stood still during the wait goes with
 * it, as the browser itself reports it ("long tasks", 50 ms and up). The speed test times such
 * freezes on a slowed laptop; this says what they are on the learner's phone.
 *
 * It never adds to the wait: nothing is sent until things have been quiet for FLUSH_MS or the
 * page goes away. No learner text: screens are SvelteKit route ids, which have no ids or
 * titles in them.
 */
import type { beforeNavigate } from "$app/navigation";
import type { components } from "./api-types";

export type TapTiming = Required<components["schemas"]["TapTiming"]>;

type BeforeNavigate = Parameters<Parameters<typeof beforeNavigate>[0]>[0];

const QUIET_MS = 150;
const GIVE_UP_MS = 60_000;
/** A page change this long after the last tap was not its doing (a hands-free hand-off). */
const CLAIM_MS = 10_000;
const FLUSH_MS = 10_000;
/** The server's cap on one send. */
const MAX_BATCH = 50;

interface Tap {
  id: string;
  at: number;
  started: number;
  out: number;
  requests: number;
  lastAnswer: number;
  moving: boolean;
  freeze: number;
  what: Pick<TapTiming, "action" | "screen" | "to"> | null;
}

let send: ((taps: TapTiming[]) => void) | null = null;
/** The last finger down: a tap only once it opens or grades something. */
let candidate: Tap | null = null;
/** The tap whose wait is being timed. */
let active: Tap | null = null;
let batch: TapTiming[] = [];
let quietTimer: ReturnType<typeof setTimeout> | undefined;
let giveUpTimer: ReturnType<typeof setTimeout> | undefined;
let flushTimer: ReturnType<typeof setTimeout> | undefined;
/** Watches for freezes; null in a browser that does not report them. */
let freezes: PerformanceObserver | null = null;

/** Give each freeze to the taps it held up: one still going when the finger landed counts. */
function noteFreezes(tasks: PerformanceEntryList): void {
  for (const tap of [candidate, active]) {
    for (const { startTime, duration } of tasks) {
      if (tap && startTime + duration > tap.started) tap.freeze = Math.max(tap.freeze, duration);
    }
  }
}

function watchFreezes(): PerformanceObserver | null {
  if (!globalThis.PerformanceObserver?.supportedEntryTypes?.includes("longtask")) return null;
  const watcher = new PerformanceObserver((list) => noteFreezes(list.getEntries()));
  watcher.observe({ type: "longtask" });
  return watcher;
}

function newTap(): Tap {
  const started = performance.now();
  // Not randomUUID: that needs a secure context, and the dev server on a LAN address is not one.
  const id = Math.random().toString(36).slice(2, 10).padEnd(1, "0");
  return {
    id,
    at: Date.now(),
    started,
    out: 0,
    requests: 0,
    lastAnswer: started,
    moving: false,
    freeze: 0,
    what: null,
  };
}

function freshCandidate(): Tap | null {
  return candidate && performance.now() - candidate.started <= CLAIM_MS ? candidate : null;
}

function finish(end: TapTiming["end"]): void {
  if (!active?.what) return;
  clearTimeout(quietTimer);
  clearTimeout(giveUpTimer);
  // Its last answer is in, so only the quiet was cut short: the screen was there.
  if (end === "left" && !active.moving && active.out === 0) end = "done";
  const until = end === "done" ? active.lastAnswer : performance.now();
  // The last drawing may be over and not reported yet.
  if (freezes) noteFreezes(freezes.takeRecords());
  const { id, at, started, requests, what } = active;
  const freeze = freezes && Math.round(active.freeze);
  const coarse = globalThis.matchMedia?.("(pointer: coarse)").matches ?? false;
  active = null;
  batch.push({ id, at, ...what, ms: Math.round(until - started), requests, end, freeze, coarse });
  if (batch.length >= MAX_BATCH) flush();
  else {
    clearTimeout(flushTimer);
    flushTimer = setTimeout(flush, FLUSH_MS);
  }
}

function flush(): void {
  clearTimeout(flushTimer);
  if (batch.length === 0) return;
  const taps = batch;
  batch = [];
  send?.(taps);
}

function settle(): void {
  clearTimeout(quietTimer);
  if (active && !active.moving && active.out === 0) {
    quietTimer = setTimeout(() => finish("done"), QUIET_MS);
  }
}

function begin(tap: Tap, what: NonNullable<Tap["what"]>): void {
  finish("left");
  tap.what = what;
  active = tap;
  candidate = null;
  giveUpTimer = setTimeout(() => finish("gave-up"), GIVE_UP_MS - (performance.now() - tap.started));
  settle();
}

/** The learner tapped something that stays on this screen: *screen* is its route id. */
export function noteTap(action: "grade", screen: string): void {
  if (send) begin(freshCandidate() ?? newTap(), { action, screen, to: "" });
}

/** For `beforeNavigate`: a tap that opens another screen. */
export function noteNavigation(nav: BeforeNavigate): void {
  const to = nav.to?.route.id;
  if (!send || nav.willUnload || !nav.to || !to) return;
  if (nav.from?.url.pathname === nav.to.url.pathname) return;
  // Back is the browser's button, so the page never sees the finger.
  const tap = nav.type === "popstate" ? newTap() : freshCandidate();
  if (!tap) return;
  tap.moving = true;
  begin(tap, { action: "open", screen: nav.from?.route.id ?? "/", to });
  nav.complete.then(
    () => {
      tap.moving = false;
      tap.lastAnswer = performance.now();
      if (tap === active) settle();
    },
    () => {
      if (tap !== active) return;
      clearTimeout(giveUpTimer);
      active = null;
    },
  );
}

/** The header naming the tap a request belongs to; none when no tap is being timed. */
export function tapHeader(): Record<string, string> {
  const tap = active ?? freshCandidate();
  return send && tap ? { "X-TT-Tap": tap.id } : {};
}

/** Count *request* towards the tap that caused it. Its answer and its error are untouched. */
export function trackRequest<T>(request: Promise<T>): Promise<T> {
  const tap = active ?? freshCandidate();
  if (!tap) return request;
  tap.out += 1;
  tap.requests += 1;
  clearTimeout(quietTimer);
  const answered = () => {
    tap.out -= 1;
    tap.lastAnswer = performance.now();
    if (tap === active) settle();
  };
  request.then(answered, answered);
  return request;
}

/** Start timing taps, handing each batch to *sender*. Returns a stop. */
export function startTapLog(sender: (taps: TapTiming[]) => void): () => void {
  send = sender;
  freezes = watchFreezes();
  const onDown = () => {
    candidate = newTap();
  };
  const onLeave = () => {
    finish("left");
    flush();
  };
  const onVisibility = () => {
    if (document.visibilityState === "hidden") onLeave();
  };
  // Capture: a handler that stops the event must not hide the tap.
  document.addEventListener("pointerdown", onDown, { capture: true, passive: true });
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("pagehide", onLeave);
  return () => {
    document.removeEventListener("pointerdown", onDown, { capture: true });
    document.removeEventListener("visibilitychange", onVisibility);
    window.removeEventListener("pagehide", onLeave);
    onLeave();
    freezes?.disconnect();
    freezes = null;
    candidate = null;
    send = null;
  };
}
