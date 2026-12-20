/**
 * Adding a word from the reader (bd tunatale-v7c4.3). The learner tapped a word,
 * saw nothing for 38 s, left the lesson and came back to a page that never
 * learned the card had been made: the finished action re-read the transcript
 * into the page they had left.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, type TranscriptData } from "#lib/api.js";
import { createReadingActions } from "./readingActions.svelte";
import { makeWordToken } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: { submitDrill: vi.fn(), getTranscript: vi.fn(), createBaseCard: vi.fn() },
}));
vi.mock("#lib/stores/queueStats.svelte.js", () => ({ queueStatsStore: { refresh: vi.fn() } }));
vi.mock("#lib/components/ConfirmDialog.svelte", () => ({ confirmDialog: vi.fn() }));

const mockCreate = vi.mocked(api.createBaseCard);
const mockTranscript = vi.mocked(api.getTranscript);

const transcript = (tag: string): TranscriptData => ({
  lesson_id: tag,
  key_phrases: [],
  dialogue_lines: [],
});
type Created = Awaited<ReturnType<typeof api.createBaseCard>>;
const created = (id: number, recognition: object | null = {}) =>
  ({ id, was_created: true, item: { id, directions: { recognition } } }) as unknown as Created;

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const detaches: (() => void)[] = [];
function reader(contentId = "l1") {
  const setTranscript = vi.fn();
  const setError = vi.fn();
  const binding = {
    contentId,
    languageCode: "no",
    getTranscript: () => null,
    setTranscript,
    setError,
  };
  const actions = createReadingActions(binding);
  const detach = actions.attach();
  detaches.push(detach);
  return { actions, setTranscript, setError, detach, binding };
}

let n = 0;
/** A word no other test has touched: the marks are shared by every page. */
const unknown = (over = {}) =>
  makeWordToken({ lemma: `ord${++n}`, surface: `ord${n}`, active_state: "unknown", ...over });

beforeEach(() => {
  vi.clearAllMocks();
  mockTranscript.mockResolvedValue(transcript("fresh"));
});
afterEach(() => detaches.splice(0).forEach((d) => d()));

describe("adding a word from the reader", () => {
  it("creates and starts the card in one request", async () => {
    mockCreate.mockResolvedValue(created(7));
    const { actions } = reader();
    const word = unknown();
    await actions.onWordClick(word, 0);
    expect(mockCreate).toHaveBeenCalledWith(expect.objectContaining({ start: true }));
    expect(api.submitDrill).not.toHaveBeenCalled();
    expect(actions.tooltipActions.isGradeUndoable({ ...word, srs_item_id: 7 })).toBe(true);
  });

  it("marks the word while it is being added, every occurrence, and no other word", async () => {
    const add = deferred<Created>();
    mockCreate.mockReturnValue(add.promise);
    const { actions } = reader();
    const word = unknown();
    const status = actions.tooltipActions.wordAddStatus;
    expect(status(word)).toBeNull();
    const done = actions.onWordClick(word, 0);
    expect(status(word)).toBe("adding");
    expect(status({ ...word, surface: "ordet" })).toBe("adding");
    expect(status(unknown())).toBeNull();
    add.resolve(created(7));
    await done;
    expect(status(word)).toBeNull();
  });

  it("keeps the mark until the page has been re-read", async () => {
    const read = deferred<TranscriptData>();
    mockCreate.mockResolvedValue(created(7));
    mockTranscript.mockReturnValue(read.promise);
    const { actions } = reader();
    const word = unknown();
    const done = actions.onWordClick(word, 0);
    await vi.waitFor(() => expect(mockTranscript).toHaveBeenCalled());
    expect(actions.tooltipActions.wordAddStatus(word)).toBe("adding");
    read.resolve(transcript("fresh"));
    await done;
    expect(actions.tooltipActions.wordAddStatus(word)).toBeNull();
  });

  it("takes a tap on another word meanwhile, and not a second one on the same word", async () => {
    const add = deferred<Created>();
    mockCreate.mockReturnValue(add.promise);
    const { actions } = reader();
    const word = unknown();
    const first = actions.onWordClick(word, 0);
    const again = actions.onWordClick(word, 0);
    const other = actions.onWordClick(unknown(), 0);
    expect(mockCreate).toHaveBeenCalledTimes(2);
    add.resolve(created(7));
    await Promise.all([first, again, other]);
  });

  it("marks a word that could not be added, until the next try", async () => {
    mockCreate.mockRejectedValueOnce(new Error("offline"));
    const { actions, setError } = reader();
    const word = unknown();
    await actions.onWordClick(word, 0);
    expect(actions.tooltipActions.wordAddStatus(word)).toBe("failed");
    expect(setError).toHaveBeenLastCalledWith("offline");
    mockCreate.mockResolvedValue(created(7));
    await actions.onWordClick(word, 0);
    expect(actions.tooltipActions.wordAddStatus(word)).toBeNull();
  });

  it("does not call a word failed when only the re-read failed", async () => {
    mockCreate.mockResolvedValue(created(7));
    mockTranscript.mockRejectedValue(new Error("no transcript"));
    const { actions, setError } = reader();
    const word = unknown();
    await actions.onWordClick(word, 0);
    expect(actions.tooltipActions.wordAddStatus(word)).toBeNull();
    expect(setError).toHaveBeenLastCalledWith("no transcript");
  });

  it("marks an unstarted card by its card, and never a started one", async () => {
    const grade = deferred<never>();
    vi.mocked(api.submitDrill).mockReturnValue(grade.promise);
    const { actions } = reader();
    const card = unknown({
      active_state: "new",
      active_direction: "production",
      srs_item_id: 900,
      is_due: false,
    });
    const done = actions.onWordClick(card, 0);
    const status = actions.tooltipActions.wordAddStatus;
    expect(status(card)).toBe("adding");
    expect(status({ ...card, srs_item_id: 901 })).toBeNull();
    expect(status({ ...card, active_state: "learning" })).toBeNull();
    grade.reject(new Error("offline"));
    await done;
    expect(status(card)).toBe("failed");
  });
});

describe("a page left and reopened while a word is being added", () => {
  it("shows the mark, and the finished action refreshes the page on screen", async () => {
    const add = deferred<Created>();
    mockCreate.mockReturnValue(add.promise);
    const left = reader();
    const word = unknown();
    const done = left.actions.onWordClick(word, 0);
    left.detach();

    const back = reader();
    expect(back.actions.tooltipActions.wordAddStatus(word)).toBe("adding");
    await back.actions.onWordClick(word, 0);
    expect(mockCreate).toHaveBeenCalledTimes(1);
    add.resolve(created(7));
    await done;

    expect(back.setTranscript).toHaveBeenCalledWith(transcript("fresh"));
    expect(left.setTranscript).not.toHaveBeenCalled();
    expect(back.actions.tooltipActions.isGradeUndoable({ ...word, srs_item_id: 7 })).toBe(true);
  });

  it("says so on the page on screen when the add fails", async () => {
    const add = deferred<Created>();
    mockCreate.mockReturnValue(add.promise);
    const left = reader();
    const word = unknown();
    const done = left.actions.onWordClick(word, 0);
    left.detach();
    const back = reader();
    add.reject(new Error("offline"));
    await done;
    expect(back.setError).toHaveBeenLastCalledWith("offline");
    expect(back.actions.tooltipActions.wordAddStatus(word)).toBe("failed");
  });

  it("keeps the later read when the page's own first read lands last", async () => {
    // The page opened before the card existed, so its own transcript is the old one.
    const { actions, setTranscript } = reader();
    const ownLands = actions.beginRead();
    mockCreate.mockResolvedValue(created(7));
    await actions.onWordClick(unknown(), 0);
    expect(setTranscript).toHaveBeenCalledTimes(1);
    expect(ownLands()).toBe(false);
  });

  it("reads in order land one after the other", () => {
    const { actions } = reader();
    expect(actions.beginRead()()).toBe(true);
    expect(actions.beginRead()()).toBe(true);
  });

  it("drops a re-read for a lesson the page has moved on from", async () => {
    const read = deferred<TranscriptData>();
    mockTranscript.mockReturnValue(read.promise);
    mockCreate.mockResolvedValue(created(7));
    const { actions, setTranscript, binding } = reader();
    const done = actions.onWordClick(unknown(), 0);
    await vi.waitFor(() => expect(mockTranscript).toHaveBeenCalledWith("l1"));
    binding.contentId = "l2";
    read.resolve(transcript("l1"));
    await done;
    expect(setTranscript).not.toHaveBeenCalled();
  });
});
