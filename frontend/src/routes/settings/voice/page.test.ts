/**
 * The voice command test page (tunatale-3g6z): arm a phrase, and every media action or
 * element event of the next 15 seconds is written beside it and logged, "nothing" too.
 */
import { fireEvent, render, screen, within } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("#lib/api.js", () => ({ api: { sendMediaTrace: vi.fn() } }));

import { api } from "#lib/api.js";
import { claimMediaSession } from "#lib/playback/mediaSessionOwner.js";
import {
  PHRASES,
  VOICE_ACTIONS,
  WINDOW_MS,
  createVoiceTest,
  toneWav,
} from "#lib/voiceTest.svelte.js";
import { t } from "#lib/i18n/i18n.svelte.js";
import Page from "./+page.svelte";

const send = vi.mocked(api.sendMediaTrace);
type Handler = ((d: MediaSessionActionDetails) => void) | null;
let handlers: Map<string, Handler>;
let unknown: Set<string>;
let session: {
  setActionHandler: ReturnType<typeof vi.fn>;
  metadata: unknown;
  playbackState: string;
};
let el: FakeAudio;
let playFails: Error | null;

class FakeAudio extends EventTarget {
  paused = true;
  loop = false;
  currentTime = 100;
  playbackRate = 1;
  constructor(public src: string) {
    super();
    el = this; // eslint-disable-line @typescript-eslint/no-this-alias
  }
  async play() {
    if (playFails) throw playFails;
    this.paused = false;
    this.dispatchEvent(new Event("play"));
  }
  pause() {
    if (this.paused) return;
    this.paused = true;
    this.dispatchEvent(new Event("pause"));
  }
}

const act = (action: string, details = {}) =>
  handlers.get(action)!({ action, ...details } as unknown as MediaSessionActionDetails);
const row = (phrase: string) => document.querySelector<HTMLElement>(`[data-phrase="${phrase}"]`)!;
const tap = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const arm = (phrase: string) => fireEvent.click(within(row(phrase)).getByRole("button"));
const saved = () =>
  JSON.parse(localStorage.getItem("voiceTest")!) as { lines: string[]; sent: number };
const logged = () => saved().lines.map((l) => l.replace(/^\S+ voicetest /, ""));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance", "Date"] });
  localStorage.clear();
  send.mockReset().mockImplementation(async (_, lines) => lines.length);
  handlers = new Map();
  unknown = new Set(["skipad", "voiceactivity"]);
  playFails = null;
  session = {
    setActionHandler: vi.fn((action: string, handler: Handler) => {
      if (unknown.has(action)) throw new TypeError(`${action} is not a valid enum value`);
      handlers.set(action, handler);
    }),
    metadata: null,
    playbackState: "none",
  };
  Object.defineProperty(navigator, "mediaSession", { value: session, configurable: true });
  vi.stubGlobal("Audio", FakeAudio);
  vi.stubGlobal(
    "MediaMetadata",
    class {
      constructor(public init: object) {}
    },
  );
  URL.createObjectURL = vi.fn(() => "blob:tone");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete (navigator as { mediaSession?: unknown }).mediaSession;
});

describe("starting", () => {
  it("plays a looping tone and registers every action, saying which the browser refused", async () => {
    render(Page);
    await tap("Start the sound");
    expect(el.loop).toBe(true);
    expect(session.setActionHandler.mock.calls.map(([a]) => a)).toEqual([...VOICE_ACTIONS]);
    expect(session.playbackState).toBe("playing");
    expect(logged()[0]).toMatch(
      /^device=phone accepted=play,pause,stop,.* refused=skipad,voiceactivity$/,
    );
    expect(screen.getByText("This browser does not know: skipad, voiceactivity")).toBeTruthy();
  });

  it("pauses and starts again without taking the session twice", async () => {
    render(Page);
    await tap("Start the sound");
    await tap("Pause the sound");
    expect(session.playbackState).toBe("paused");
    await tap("Start the sound");
    expect(session.setActionHandler).toHaveBeenCalledTimes(VOICE_ACTIONS.length);
  });

  it("says so when the browser will not play, and when it has no media session", async () => {
    delete (navigator as { mediaSession?: unknown }).mediaSession;
    playFails = new Error("not allowed");
    const { unmount } = render(Page);
    await tap("Start the sound");
    expect((await screen.findByRole("alert")).textContent).toBe("That didn't work: not allowed");
    expect(logged()).toEqual(["device=phone no media session in this browser"]);
    el.dispatchEvent(new Event("volumechange"));
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:tone");
  });

  it("names every action it took when the browser refused none, and needs no MediaMetadata", async () => {
    unknown.clear();
    vi.stubGlobal("MediaMetadata", undefined);
    render(Page);
    await tap("Start the sound");
    expect(logged()[0]).toMatch(/refused=none$/);
    expect(screen.queryByText(/does not know/)).toBeNull();
  });
});

describe("an armed phrase", () => {
  it("is written what arrives, with its details, and is ticked for an action only", async () => {
    render(Page);
    await tap("Start the sound");
    await arm("skip-ahead-30-seconds");
    vi.advanceTimersByTime(3200);
    el.pause(); // Google pauses the page while it listens
    act("seekforward", { seekOffset: 30, seekTime: null });
    await vi.advanceTimersByTimeAsync(0);
    const lines = [...row("skip-ahead-30-seconds").querySelectorAll("code")].map(
      (c) => c.textContent,
    );
    expect(lines).toEqual(["+3.2s el=pause", "✓ +3.2s action=seekforward seekOffset=30"]);
    expect(el.currentTime).toBe(130);
    await vi.advanceTimersByTimeAsync(WINDOW_MS);
    expect(logged().slice(-4)).toEqual([
      "device=phone phrase=skip-ahead-30-seconds armed",
      "device=phone phrase=skip-ahead-30-seconds after=3.2 el=pause",
      "device=phone phrase=skip-ahead-30-seconds after=3.2 action=seekforward seekOffset=30",
      "device=phone phrase=skip-ahead-30-seconds actions=1",
    ]);
    expect(within(row("skip-ahead-30-seconds")).queryByText("Nothing arrived")).toBeNull();
  });

  it("says nothing arrived only when its 15 seconds are over, element events or not", async () => {
    render(Page);
    await tap("Start the sound");
    await arm("turn-it-up");
    el.dispatchEvent(new Event("volumechange"));
    await vi.advanceTimersByTimeAsync(WINDOW_MS - 1);
    expect(within(row("turn-it-up")).queryByText("Nothing arrived")).toBeNull();
    expect(within(row("turn-it-up")).getByText("Listening…")).toBeTruthy();
    await vi.advanceTimersByTimeAsync(1);
    expect(within(row("turn-it-up")).getByText("Nothing arrived")).toBeTruthy();
    expect(logged().at(-1)).toBe("device=phone phrase=turn-it-up nothing arrived");
  });

  it("is closed when the next is armed, which gets what comes after", async () => {
    render(Page);
    await tap("Start the sound");
    await arm("next");
    await arm("next-song");
    act("nexttrack");
    await vi.advanceTimersByTimeAsync(0);
    expect(within(row("next")).getByText("Nothing arrived")).toBeTruthy();
    expect(row("next-song").textContent).toContain("✓ +0s action=nexttrack");
  });

  it("logs what arrives with no phrase armed, beside none", async () => {
    render(Page);
    await tap("Start the sound");
    act("nexttrack");
    el.playbackRate = 1.5;
    el.dispatchEvent(new Event("ratechange"));
    expect(logged().slice(-2)).toEqual([
      "device=phone phrase=none action=nexttrack",
      "device=phone phrase=none el=ratechange rate=1.5",
    ]);
    expect(document.querySelector("code")).toBeNull();
  });
});

it("obeys the actions a player would, so the next phrase meets a believable session", async () => {
  render(Page);
  await tap("Start the sound");
  act("pause");
  expect(el.paused).toBe(true);
  act("play");
  expect(el.paused).toBe(false);
  act("stop");
  expect(el.paused).toBe(true);
  act("seekbackward");
  expect(el.currentTime).toBe(90);
  act("seekto", { seekTime: 0, fastSeek: false });
  expect(el.currentTime).toBe(0);
  act("seekto");
  expect(el.currentTime).toBe(0);
  playFails = new Error("blocked");
  act("play"); // a refused play must not become an unhandled rejection
  await vi.advanceTimersByTimeAsync(0);
});

describe("the log", () => {
  it("keeps the phone's results and the car's apart, over a reload", async () => {
    const first = render(Page);
    await tap("Start the sound");
    await arm("next");
    act("nexttrack");
    await tap("Car");
    await vi.advanceTimersByTimeAsync(0);
    expect(row("next").querySelector(".result")).toBeNull();
    first.unmount();
    render(Page);
    expect(screen.getByRole("button", { name: "Car" }).getAttribute("aria-pressed")).toBe("true");
    await tap("Phone");
    expect(row("next").textContent).toContain("action=nexttrack");
  });

  it("is sent in batches the server takes, with where it was, and only once", async () => {
    const lines = Array.from({ length: 501 }, (_, i) => `line ${i}`);
    localStorage.setItem("voiceTest", JSON.stringify({ device: "car", lines }));
    render(Page);
    await tap("Send to TunaTale");
    expect(await screen.findByText("Sent 501 entries.")).toBeTruthy();
    expect(send.mock.calls).toEqual([
      ["voice-car", lines.slice(0, 500)],
      ["voice-car", ["line 500"]],
    ]);
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Send to TunaTale" }).disabled,
    ).toBe(true);
  });

  it("keeps what a failed send did not deliver", async () => {
    localStorage.setItem("voiceTest", JSON.stringify({ lines: ["a", "b"] }));
    send.mockRejectedValueOnce("no signal");
    render(Page);
    await tap("Send to TunaTale");
    expect((await screen.findByRole("alert")).textContent).toBe("That didn't work: no signal");
    expect(
      screen.getByRole<HTMLButtonElement>("button", { name: "Send to TunaTale" }).disabled,
    ).toBe(false);
  });

  it("is emptied by Clear", async () => {
    render(Page);
    await tap("Start the sound");
    await arm("next");
    await tap("Clear");
    expect(row("next").querySelector(".result")).toBeNull();
    expect(saved()).toMatchObject({ lines: [], sent: 0 });
  });

  it("starts empty from a broken store, and works with none", () => {
    localStorage.setItem("voiceTest", "{not json");
    const broken = createVoiceTest();
    expect([broken.device, broken.unsent]).toEqual(["phone", 0]);
    const full = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("full");
    });
    broken.arm("next");
    expect(broken.result("next")).toEqual({ heard: [], done: false });
    full.mockRestore();
    broken.destroy();
  });
});

describe("leaving", () => {
  it("stops the sound and gives the session back", async () => {
    const { unmount } = render(Page);
    await tap("Start the sound");
    unmount();
    expect(el.paused).toBe(true);
    expect([...handlers.values()].every((h) => h === null)).toBe(true);
    expect([session.metadata, session.playbackState]).toEqual([null, "none"]);
  });

  it("leaves the session alone when the next page's player has it already", async () => {
    const { unmount } = render(Page);
    await tap("Start the sound");
    claimMediaSession(Symbol("player"));
    unmount();
    expect(handlers.get("play")).not.toBeNull();
    expect(session.metadata).not.toBeNull();
  });
});

it("the tone is a real WAV that makes a sound, long enough to seek to 2 minutes in", () => {
  const bytes = new Uint8Array(toneWav(1));
  expect(new TextDecoder().decode(bytes.slice(0, 4))).toBe("RIFF");
  expect(bytes.length).toBe(44 + 8000);
  expect(new Set(bytes.slice(44)).size).toBeGreaterThan(3); // silence would be one value
});

it("asks each command in two wordings, no wording twice", () => {
  const all = PHRASES.flat();
  expect(new Set(all).size).toBe(all.length);
  expect(all.length).toBe(40);
  // The id is the words: a log line can be read without the label file.
  for (const phrase of all) expect(t(`voiceTest.say.${phrase}`)).toBe(phrase.replaceAll("-", " "));
});
