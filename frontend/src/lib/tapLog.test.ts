import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { noteNavigation, noteTap, startTapLog, tapHeader, trackRequest } from "./tapLog";

type Sent = Parameters<Parameters<typeof startTapLog>[0]>[0];

let sent: Sent;
let stop: () => void;

beforeEach(() => {
  vi.useFakeTimers({ now: 1_798_150_000_000 });
  sent = [];
  stop = startTapLog((taps) => sent.push(...taps));
});
afterEach(() => {
  stop();
  vi.useRealTimers();
});

const press = () => document.dispatchEvent(new Event("pointerdown"));
const hide = () => window.dispatchEvent(new Event("pagehide"));
const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

/** A request that answers after *ms*. */
function request(ms: number, fails = false): Promise<unknown> {
  const answer = new Promise((ok, no) => setTimeout(fails ? () => no(new Error("x")) : ok, ms));
  return trackRequest(answer).catch(() => {});
}

function navigate(
  over: Partial<{ type: string; from: string; to: string; fromPath: string; toPath: string }> = {},
) {
  let arrive!: () => void;
  let drop!: () => void;
  const complete = new Promise<void>((ok, no) => {
    arrive = ok;
    drop = () => no(new Error("aborted"));
  });
  const {
    type = "link",
    from = "/",
    to = "/c/[curriculumId]",
    fromPath = "/",
    toPath = "/c/funeral",
  } = over;
  noteNavigation({
    type,
    willUnload: false,
    from: { route: { id: from }, url: new URL(`http://x${fromPath}`) },
    to: { route: { id: to }, url: new URL(`http://x${toPath}`) },
    complete,
  } as never);
  return { arrive, drop };
}

describe("a tap that opens a screen", () => {
  it("waits until the screen is there and its last request has answered", async () => {
    press();
    await wait(80); // the finger lifts; the wait is from when it landed
    const nav = navigate();
    void request(400);
    await wait(400);
    nav.arrive();
    await wait(0);
    void request(300); // what the new page asks for itself
    void request(900);
    await wait(2000);
    hide();
    expect(sent).toEqual([
      {
        id: expect.stringMatching(/^[a-z0-9]{1,16}$/),
        at: 1_798_150_000_000,
        action: "open",
        screen: "/",
        to: "/c/[curriculumId]",
        ms: 1380,
        requests: 3,
        end: "done",
        freeze: null, // jsdom reports no long tasks
        coarse: false,
      },
    ]);
  });

  it("counts a request that began under the finger, before the page change (hover preload)", async () => {
    press();
    void request(500);
    await wait(50);
    const nav = navigate();
    await wait(450);
    nav.arrive();
    await wait(1000);
    hide();
    expect(sent[0]).toMatchObject({ ms: 500, requests: 1 });
  });

  it("a request that fails ends its wait too", async () => {
    press();
    const nav = navigate();
    nav.arrive();
    await wait(0);
    void request(250, true);
    await wait(1000);
    hide();
    expect(sent[0]).toMatchObject({ ms: 250, end: "done" });
  });

  it("Back is a tap of its own, though the page never sees a finger", async () => {
    navigate({ type: "popstate" }).arrive();
    await wait(1000);
    hide();
    expect(sent).toHaveLength(1);
  });

  it.each([
    ["the page change came by itself, with no tap", { tap: false, over: { type: "goto" } }],
    ["only the address's query changed", { tap: true, over: { toPath: "/?q=x" } }],
  ])("nothing is logged when %s", async (_name, { tap, over }) => {
    if (tap) press();
    navigate(over).arrive();
    await wait(1000);
    hide();
    expect(sent).toEqual([]);
  });

  it("nothing is logged for a tap long before a page change it did not cause", async () => {
    press();
    await wait(10_001);
    navigate({ type: "goto" }).arrive();
    await wait(1000);
    hide();
    expect(sent).toEqual([]);
  });

  it("a page change that was called off is not a wait", async () => {
    press();
    navigate().drop();
    await wait(1000);
    hide();
    expect(sent).toEqual([]);
  });

  it("a second link tapped before the first page came: the first wait is left, the second goes on", async () => {
    press();
    const first = navigate();
    await wait(300);
    press();
    const second = navigate({ to: "/cards", toPath: "/cards" });
    first.drop(); // what the router does with the page change it replaced
    await wait(200);
    second.arrive();
    await wait(1000);
    hide();
    expect(sent.map((s) => [s.to, s.ms, s.end])).toEqual([
      ["/c/[curriculumId]", 300, "left"],
      ["/cards", 200, "done"],
    ]);
  });

  it.each([{ willUnload: true }, { to: null }, { to: { route: { id: null } } }])(
    "leaving the app is not a screen: %o",
    async (over) => {
      press();
      const url = new URL("http://x/a");
      const base = { type: "link", from: null, complete: Promise.resolve(), willUnload: false };
      noteNavigation({ ...base, to: { route: { id: "/cards" }, url }, ...over } as never);
      await wait(1000);
      hide();
      expect(sent).toEqual([]);
    },
  );

  it("the first screen of a visit has no screen before it", async () => {
    press();
    noteNavigation({
      type: "link",
      willUnload: false,
      from: null,
      to: { route: { id: "/cards" }, url: new URL("http://x/cards") },
      complete: Promise.resolve(),
    } as never);
    await wait(1000);
    hide();
    expect(sent[0]).toMatchObject({ screen: "/", to: "/cards" });
  });
});

describe("a grade", () => {
  it("waits for the save and the next card, on its own screen", async () => {
    press();
    noteTap("grade", "/review");
    const saved = request(200);
    await wait(200);
    await saved;
    void request(300);
    await wait(1000);
    hide();
    expect(sent[0]).toMatchObject({
      action: "grade",
      screen: "/review",
      to: "",
      ms: 500,
      requests: 2,
      end: "done",
    });
  });

  it("by keyboard, with no finger, starts when it is noted", async () => {
    noteTap("grade", "/review");
    void request(120);
    await wait(1000);
    hide();
    expect(sent[0]).toMatchObject({ ms: 120 });
  });
});

describe("a learner who does not wait", () => {
  it("the next tap that opens something ends the wait before it as left", async () => {
    press();
    noteTap("grade", "/review");
    void request(5000);
    await wait(700);
    press();
    navigate({ from: "/review", fromPath: "/review", toPath: "/cards", to: "/cards" }).arrive();
    await wait(6000);
    hide();
    expect(sent.map((s) => [s.action, s.ms, s.end])).toEqual([
      ["grade", 700, "left"],
      ["open", 0, "done"],
    ]);
  });

  it("a quick next tap after the answer is in does not make it left", async () => {
    press();
    noteTap("grade", "/review");
    void request(200);
    await wait(260);
    noteTap("grade", "/review");
    hide();
    expect(sent[0]).toMatchObject({ ms: 200, end: "done" });
  });

  it("a scroll while the screen loads does not end it", async () => {
    press();
    noteTap("grade", "/review");
    void request(900);
    await wait(300);
    press();
    await wait(2000);
    hide();
    expect(sent[0]).toMatchObject({ ms: 900, end: "done" });
  });

  it("putting the phone away in the middle of a wait logs it as left, and sends at once", async () => {
    press();
    noteTap("grade", "/review");
    void request(5000);
    await wait(400);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    expect(sent).toMatchObject([{ ms: 400, end: "left" }]);
  });

  it("coming back to the page sends nothing", async () => {
    noteTap("grade", "/review");
    await wait(1000);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    expect(sent).toEqual([]);
  });

  it("a wait with no end is given up after a minute", async () => {
    noteTap("grade", "/review");
    void trackRequest(new Promise(() => {}));
    await wait(61_000);
    hide();
    expect(sent[0]).toMatchObject({ ms: 60_000, end: "gave-up" });
  });
});

describe("sending", () => {
  it("is late and in one batch: ten quiet seconds after the last wait", async () => {
    noteTap("grade", "/review");
    await wait(5000);
    noteTap("grade", "/review");
    await wait(9000);
    expect(sent).toEqual([]);
    await wait(2000);
    expect(sent).toHaveLength(2);
    hide();
    expect(sent).toHaveLength(2);
  });

  it("never holds more than the server takes at once", async () => {
    for (let n = 0; n < 51; n++) {
      noteTap("grade", "/review");
      await wait(200);
    }
    expect(sent).toHaveLength(50);
  });
});

// tunatale-xnv9.22: what the owner's phone does with the work the speed test times on a laptop.
describe("the longest freeze after a tap", () => {
  type Task = { startTime: number; duration: number };
  let report: (tasks: Task[]) => void;
  let unread: Task[];
  let watching: boolean;
  class LongTasks {
    static supportedEntryTypes = ["longtask"];
    constructor(told: (list: { getEntries(): Task[] }) => void) {
      report = (tasks) => told({ getEntries: () => tasks });
    }
    observe = () => void (watching = true);
    disconnect = () => void (watching = false);
    takeRecords = () => unread.splice(0);
  }
  const at = (ago: number, duration: number) => ({
    startTime: performance.now() - ago,
    duration,
  });

  beforeEach(() => {
    unread = [];
    stop();
    vi.stubGlobal("PerformanceObserver", LongTasks);
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q === "(pointer: coarse)" }));
    stop = startTapLog((taps) => sent.push(...taps));
  });
  afterEach(() => {
    stop();
    expect(watching).toBe(false);
    vi.unstubAllGlobals();
  });

  async function grade(during: () => void) {
    press();
    noteTap("grade", "/review");
    await wait(100);
    during();
    await wait(1000);
    hide();
    return sent.at(-1)!;
  }

  it("is the longest one, whole milliseconds, on a screen under a finger", async () => {
    const tap = await grade(() => report([at(90, 60), at(30, 205.6), at(10, 80)]));
    expect(tap).toMatchObject({ freeze: 206, coarse: true });
  });

  it("is 0 when nothing froze", async () => {
    expect((await grade(() => {})).freeze).toBe(0);
  });

  it("counts one that began before the finger landed, not one already over", async () => {
    expect((await grade(() => report([at(150, 120)]))).freeze).toBe(120);
    expect((await grade(() => report([at(400, 250)]))).freeze).toBe(0);
  });

  it("counts one the browser has not reported yet when the wait ends", async () => {
    expect((await grade(() => unread.push(at(20, 90)))).freeze).toBe(90);
  });

  it("belongs to its own tap", async () => {
    await grade(() => report([at(10, 300)]));
    expect((await grade(() => report([at(10, 70)]))).freeze).toBe(70);
  });
});

describe("the header", () => {
  it("names the tap on what it caused, and nothing once the screen is there", async () => {
    expect(tapHeader()).toEqual({});
    press();
    noteTap("grade", "/review");
    const header = tapHeader();
    expect(header["X-TT-Tap"]).toMatch(/^[a-z0-9]{1,16}$/);
    await wait(1000);
    hide();
    expect(sent[0].id).toBe(header["X-TT-Tap"]);
    expect(tapHeader()).toEqual({});
  });

  it("is off, with every note ignored, until the log is started", async () => {
    stop();
    press();
    noteTap("grade", "/review");
    expect(tapHeader()).toEqual({});
    await wait(20_000);
    hide();
    expect(sent).toEqual([]);
    stop = startTapLog(() => {});
  });
});

it("a tracked request keeps its answer and its error", async () => {
  await expect(trackRequest(Promise.resolve(7))).resolves.toBe(7);
  await expect(trackRequest(Promise.reject(new Error("no")))).rejects.toThrow("no");
});
