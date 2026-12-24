/**
 * The voice command test (tunatale-3g6z): which media actions "Hey Google" sends a web
 * page, phrase by phrase, on the phone and in the car.
 *
 * It plays a quiet tone, because Android gives a media session only to a page that is
 * really playing something, and registers a handler for every action there is. Arm a
 * phrase, say it, and everything that arrives in the next 15 seconds is written beside
 * it. "Nothing arrived" is a result, and is logged as one.
 *
 * The log is kept on the device, like `mediaTrace.ts`'s and for its reason: a car is often
 * out of reach of the server. It is its own buffer, so a session of forty phrases neither
 * needs the button log switched on nor pushes a drive's lines out of it.
 */
import { api } from "#lib/api.js";
import { claimMediaSession, releaseMediaSession } from "#lib/playback/mediaSessionOwner.js";

/** Every action in the spec. Which ones a browser refuses is itself a result. */
export const VOICE_ACTIONS = [
  "play",
  "pause",
  "stop",
  "seekbackward",
  "seekforward",
  "seekto",
  "previoustrack",
  "nexttrack",
  "skipad",
  "togglemicrophone",
  "togglecamera",
  "hangup",
  "previousslide",
  "nextslide",
  "enterpictureinpicture",
  "voiceactivity",
] as const;

/**
 * What to say after "Hey Google": two wordings of each, by id. The words are the
 * `voiceTest.say.*` messages; the log keeps the id, so it never depends on a label.
 */
export const PHRASES = [
  ["next", "next-song"],
  ["previous", "previous-song"],
  ["pause", "pause-the-music"],
  ["play", "play-the-music"],
  ["stop", "stop-playing"],
  ["resume", "continue-playing"],
  ["skip-ahead-30-seconds", "fast-forward-30-seconds"],
  ["go-back-10-seconds", "rewind-10-seconds"],
  ["rewind", "rewind-a-bit"],
  ["fast-forward", "fast-forward-a-bit"],
  ["skip-to-the-next-track", "skip-this-track"],
  ["next-chapter", "skip-to-the-next-chapter"],
  ["restart", "start-over"],
  ["seek-to-2-minutes", "go-to-2-minutes"],
  ["play-faster", "speed-up"],
  ["play-slower", "slow-down"],
  ["normal-speed", "play-at-normal-speed"],
  ["repeat", "repeat-this"],
  ["turn-it-up", "volume-up"],
  ["turn-it-down", "volume-down"],
] as const;
export type Phrase = (typeof PHRASES)[number][number];

export const WINDOW_MS = 15_000;
/** Long enough for "seek to 2 minutes" and a skip of 30 seconds to have somewhere to go. */
export const TONE_SECONDS = 600;
const SEND_LINES = 500; // the server's own limit for one send
const STORAGE_KEY = "voiceTest";
const ELEMENT_EVENTS = ["play", "pause", "ratechange", "volumechange"] as const;

export type Device = "phone" | "car";
export interface Heard {
  /** Seconds after the phrase was armed. */
  after: number;
  what: string;
  action: boolean;
}
export interface Result {
  heard: Heard[];
  done: boolean;
}

interface Saved {
  device: Device;
  results: Record<string, Result>;
  lines: string[];
  sent: number;
}

/** A quiet 220 Hz tone as a WAV file: 8-bit mono, 8 kHz. Not silence, which may hold no session. */
export function toneWav(seconds: number): ArrayBuffer {
  const rate = 8000;
  const count = rate * seconds;
  const buffer = new ArrayBuffer(44 + count);
  const view = new DataView(buffer);
  const text = (at: number, s: string) =>
    [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  view.setUint32(4, 36 + count, true);
  text(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate, true);
  view.setUint16(32, 1, true);
  view.setUint16(34, 8, true);
  text(36, "data");
  view.setUint32(40, count, true);
  for (let i = 0; i < count; i++)
    view.setUint8(44 + i, 128 + Math.round(4 * Math.sin((2 * Math.PI * 220 * i) / rate)));
  return buffer;
}

/** The parts of a MediaSessionActionDetails that say something, as `key=value` fields. */
function fields(details: MediaSessionActionDetails): string {
  return (["seekOffset", "seekTime", "fastSeek"] as const)
    .filter((key) => details[key] !== undefined && details[key] !== null)
    .map((key) => ` ${key}=${details[key]}`)
    .join("");
}

function load(): Saved {
  const empty: Saved = { device: "phone", results: {}, lines: [], sent: 0 };
  try {
    return { ...empty, ...JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") };
  } catch {
    return empty;
  }
}

export function createVoiceTest() {
  const saved = load();
  const token = Symbol("voice-test");
  let device = $state<Device>(saved.device);
  let results = $state<Record<string, Result>>(saved.results);
  let lines = $state<string[]>(saved.lines);
  let sent = $state(saved.sent);
  let armed = $state<Phrase | null>(null);
  let playing = $state(false);
  let refused = $state<string[]>([]);
  let audio: HTMLAudioElement | null = null;
  let url = "";
  let armedAt = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const listeners = new AbortController();

  const key = (phrase: Phrase) => `${device}|${phrase}`;

  function save() {
    try {
      localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({ device, results, lines, sent } satisfies Saved),
      );
    } catch {
      /* storage is full or off: the page still shows what arrived */
    }
  }

  function log(what: string) {
    lines.push(`${new Date().toISOString()} voicetest device=${device} ${what}`);
    save();
  }

  function heard(what: string, action: boolean) {
    if (armed === null) {
      log(`phrase=none ${what}`);
      return;
    }
    const after = Math.round((performance.now() - armedAt) / 100) / 10;
    results[key(armed)].heard.push({ after, what, action });
    log(`phrase=${armed} after=${after} ${what}`);
  }

  /** Close the armed phrase: its window is over, or another was armed. */
  function settle() {
    clearTimeout(timer);
    if (armed === null) return;
    const result = results[key(armed)];
    result.done = true;
    const actions = result.heard.filter((h) => h.action).length;
    log(`phrase=${armed} ${actions === 0 ? "nothing arrived" : `actions=${actions}`}`);
    armed = null;
  }

  function arm(phrase: Phrase) {
    settle();
    armed = phrase;
    armedAt = performance.now();
    results[key(phrase)] = { heard: [], done: false };
    log(`phrase=${phrase} armed`);
    timer = setTimeout(settle, WINDOW_MS);
  }

  /** Do what a player would, so the next phrase meets a session in a believable state. */
  function obey(el: HTMLAudioElement, details: MediaSessionActionDetails) {
    const jump = details.seekOffset ?? 10;
    if (details.action === "play") void el.play().catch(() => {});
    else if (details.action === "pause" || details.action === "stop") el.pause();
    else if (details.action === "seekforward") el.currentTime += jump;
    else if (details.action === "seekbackward") el.currentTime -= jump;
    else if (details.action === "seekto" && details.seekTime != null)
      el.currentTime = details.seekTime;
  }

  function takeSession(el: HTMLAudioElement) {
    const session = navigator.mediaSession;
    if (!session) {
      log("no media session in this browser");
      return;
    }
    claimMediaSession(token);
    for (const action of VOICE_ACTIONS) {
      // Each in its own try: a browser throws a TypeError for an action it does not know.
      try {
        session.setActionHandler(action as MediaSessionAction, (details) => {
          heard(`action=${details.action}${fields(details)}`, true);
          obey(el, details);
        });
      } catch {
        refused.push(action);
      }
    }
    log(
      `accepted=${VOICE_ACTIONS.filter((a) => !refused.includes(a)).join(",")} refused=${refused.join(",") || "none"}`,
    );
    log(`ua=${navigator.userAgent.slice(0, 200)}`);
    try {
      session.metadata = new MediaMetadata({ title: "TunaTale", artist: "Voice test" });
    } catch {
      /* no MediaMetadata here: the handlers are what matters */
    }
  }

  async function start() {
    if (audio === null) {
      url = URL.createObjectURL(new Blob([toneWav(TONE_SECONDS)], { type: "audio/wav" }));
      const el = new Audio(url);
      el.loop = true;
      for (const name of ELEMENT_EVENTS) {
        const note = () => {
          playing = !el.paused;
          if (navigator.mediaSession)
            navigator.mediaSession.playbackState = el.paused ? "paused" : "playing";
          heard(`el=${name}${name === "ratechange" ? ` rate=${el.playbackRate}` : ""}`, false);
        };
        el.addEventListener(name, note, { signal: listeners.signal });
      }
      audio = el;
      takeSession(el);
    }
    await audio.play();
  }

  function toggle() {
    if (playing) audio?.pause();
    else return start();
  }

  function setDevice(next: Device) {
    settle();
    device = next;
    save();
  }

  /** Send what has not been sent yet; returns how many lines the server kept. */
  async function send(): Promise<number> {
    settle();
    let kept = 0;
    while (sent < lines.length) {
      const batch = lines.slice(sent, sent + SEND_LINES);
      kept += await api.sendMediaTrace(`voice-${device}`, batch);
      sent += batch.length;
      save();
    }
    return kept;
  }

  function clear() {
    clearTimeout(timer);
    armed = null;
    results = {};
    lines = [];
    sent = 0;
    save();
  }

  function destroy() {
    settle();
    listeners.abort();
    if (audio === null) return;
    audio.pause();
    URL.revokeObjectURL(url);
    // Somebody else may have claimed the session already: the next page's player inits first.
    if (!navigator.mediaSession || !releaseMediaSession(token)) return;
    for (const action of VOICE_ACTIONS) {
      if (!refused.includes(action))
        navigator.mediaSession.setActionHandler(action as MediaSessionAction, null);
    }
    navigator.mediaSession.metadata = null;
    navigator.mediaSession.playbackState = "none";
  }

  return {
    get device() {
      return device;
    },
    get armed() {
      return armed;
    },
    get playing() {
      return playing;
    },
    get refused() {
      return refused;
    },
    get unsent() {
      return lines.length - sent;
    },
    result: (phrase: Phrase): Result | undefined => results[key(phrase)],
    arm,
    toggle,
    setDevice,
    send,
    clear,
    destroy,
  };
}
