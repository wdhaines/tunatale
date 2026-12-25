import { untrack } from "svelte";
import type { Cue, CueRef, LessonAudio } from "#lib/api.js";
import { mediaTrace, mediaTraceSource } from "#lib/mediaTrace.js";
import { claimMediaSession, releaseMediaSession } from "./mediaSessionOwner";
import { adoptParkedKeepAlive, createKeepAlive, parkKeepAlive, type KeepAlive } from "./keepAlive";
import type { SectionType } from "#lib/sectionTypes.js";

// The hands-free pass sequence, in order of playback. One const so a later
// change is a single edit. Matches LessonPlayer.svelte's pill model
// (resolveSectionType): key_phrases -> natural_speed -> slow_speed -> translated.
//
// key_phrases leads because a hands-free listen that STARTS in the Key Phrases
// phase should hand off to the dialogue on its own rather than stopping the
// stereo dead at the last phrase. It only ever leads for a listener already on
// that track: the advance is indexed from whatever is playing, so turning
// hands-free on mid-dialogue still starts at that pass and never rewinds into
// the key phrases.
//
// `satisfies`, not an annotation: the tokens are the shared SectionType set, so
// a misspelling here is a compile error, and the order and the literal types
// stay exactly as written.
export const HANDS_FREE_SEQUENCE = [
  "key_phrases",
  "natural_speed",
  "slow_speed",
  "translated",
  // Take-a-role follows the English pass (owner, 2026-12-06, tunatale-h0q3.88):
  // the learner says one character's lines, in the role setRoleTrack chose.
  "take_role",
  // The affix drill closes a lesson that has one: it asks for forms the
  // passes above have just been using.
  "affix_drill",
] as const satisfies readonly SectionType[];

// Where each track sits in HANDS_FREE_SEQUENCE, for the Section ▶ button
// (tunatale-0w2w). The user's order, 2026-09-21: "Key Phrases, Natural, Slow,
// EN last, next lesson" — so every English variant (after/before, natural/slow)
// is the one EN step, and ▶ from any of them hands off to the next lesson.
// A Map, not an object literal: an object would answer `constructor` and
// `__proto__` from Object.prototype.
// The passes hands-free may skip (tunatale-i3ds, the owner's call 2026-12-05):
// Natural, Enunciated (every Speed level is the one slow_speed track) and
// English. Key phrases and the affix drill always play — 9 of 17 Cebuano
// lessons are drill-only, and a switchable drill would leave them empty.
export const SKIPPABLE_PASSES = [
  "natural_speed",
  "slow_speed",
  "translated",
  "take_role",
] as const satisfies readonly SectionType[];

// What a dialogues-only run plays of a lesson (tunatale-h0q3.120). Its own list,
// not more SKIPPABLE_PASSES: key phrases and the drill always play in the full
// sequence, and only a run steps over them.
const DIALOGUE_RUN_PASSES: readonly SectionType[] = ["natural_speed", "slow_speed", "translated"];

const SEQUENCE_STEP: ReadonlyMap<string, number> = new Map([
  ["key_phrases", 0],
  ["natural_speed", 1],
  ["slow_speed", 2],
  ["translated", 3],
  ["slow_translated", 3],
  ["en_translated", 3],
  ["slow_en_translated", 3],
  ["take_role", 4],
  ["affix_drill", 5],
]);

// Art for the lock screen / car head unit. One entry, shared by BOTH
// MediaMetadata constructions — the timeupdate listener replaces the whole
// object, so a seed-only entry would vanish at the first section change.
const MEDIA_ARTWORK = [{ src: "/icon-512.png", sizes: "512x512", type: "image/png" }];

export interface PlaybackController {
  readonly currentCue: Cue | null;
  readonly currentSectionIndex: number | null;
  readonly currentSectionTitle: string;
  readonly playing: boolean;
  /** The recording it should be playing did not load: it goes on by itself once the server has it. */
  readonly waiting: boolean;
  readonly currentTime: number;
  readonly duration: number;
  readonly playbackRate: number;
  readonly handsFree: boolean;
  readonly repeatLesson: boolean;
  readonly repeatLatched: boolean;
  /** How much of a drill step Repeat is looping: 1 its cue, 2 the pause too, 3 the answer too. Null on any other line. */
  readonly repeatDepth: number | null;
  readonly activeSectionType: string | null;
  readonly activeCues: Cue[] | null;
  // Whether the Section ▶ button has anywhere to go. True on every track of the
  // sequence, the EN step included — ▶ there hands off to the next lesson.
  readonly hasNextSection: boolean;
  // The section a saved resume offset belongs to, while that offset is still
  // waiting for loadedmetadata; null once applied or discarded, or when there
  // is no offset or the saved value predates per-section resume. Not reactive —
  // it is read once, at mount.
  readonly resumeSection: string | null;

  play(): void;
  pause(): void;
  togglePlay(): void;
  seekBy(delta: number): void;
  seekTo(time: number): void;
  seekToCue(cue: Cue): void;
  nextSection(): void;
  prevSection(): void;
  restartSection(): void;
  // Section ▶ button action: the next step of HANDS_FREE_SEQUENCE this lesson
  // has, from its start; from the EN step, the next-lesson hand-off. The same
  // with hands-free on or off. Unlike nextSection(), which seeks by cue
  // section_index and is a silent no-op in track mode.
  nextSectionAction(): void;
  nextCue(): void;
  prevCue(): void;
  repeatCue(): void;
  toggleRepeatLatch(): void;
  selectTrack(sectionType: string, seekRef?: CueRef | null, fromStart?: boolean): void;
  /**
   * Which take_role track `selectTrack("take_role")` plays: the character's,
   * cued by the line before (englishCue false) or by its English (true). Every
   * route to that type reads it, the hands-free advance included. Selecting
   * nothing: the caller reselects when the change should be heard now.
   */
  setRoleTrack(role: string | null, englishCue: boolean, names?: boolean): void;
  findPlayableCue(ref: CueRef): Cue | null;
  playRef(ref: CueRef): void;
  /**
   * Play exactly this cue of a section's recording, switching to it if another
   * is playing. Unlike playRef, which lands on the FIRST cue carrying a ref: a
   * story drill's instruction and model share one (tunatale-fyhu).
   */
  playCue(sectionType: string, cue: Cue): void;
  setRate(rate: number): void;
  setEnunciationRate(rate: number): void;
  setHandsFree(v: boolean): void;
  /**
   * The passes hands-free steps over (auto-advance, Section ▶/◀, the Repeat
   * loop). Read when the controller advances, so a change never interrupts the
   * pass that is playing. Anything outside SKIPPABLE_PASSES is ignored.
   */
  setSkippedPasses(passes: readonly SectionType[]): void;
  setRepeatLesson(v: boolean): void;
  /**
   * In a dialogues-only run the sequence is the lesson's dialogue passes alone.
   * Like setSkippedPasses it is read when the controller advances: what is
   * playing goes on, and a part picked by hand still plays.
   */
  setDialogueRun(v: boolean): void;
  /**
   * Go to the start of the sequence's first pass, dropping any saved place, and
   * play it unless *play* is false. No-op when the lesson has no pass to play.
   */
  restartSequence(play?: boolean): void;
  destroy(): void;
}

interface Deps {
  createAudio?: () => HTMLAudioElement;
  // The silent second player that holds the media session open across a track
  // swap (see keepAlive.ts). Tests pass a double; the app takes the default.
  keepAlive?: KeepAlive;
  mediaSession?: MediaSession;
  storage?: Storage;
  lessonId: string;
  lessonTitle?: string;
  /**
   * The full-lesson audio URL, or null when there IS no full-lesson file.
   *
   * tunatale-guzo.3: a render now produces only the section files, so a lesson
   * rendered since has no full file and this URL 404s. Track mode passes null
   * and the init must then leave `src` alone — a browser's default is "", a
   * relative URL that resolves to the current page rather than to audio, and
   * `audioEl.src = null` would be worse still (it stringifies to "null").
   * A section is selected by `selectTrack` before anything can play.
   */
  audioUrl: string | null;
  audio: LessonAudio;
  sectionUrl?: (audioId: string) => string;
  // Fired when a hands-free run reaches the end of HANDS_FREE_SEQUENCE and has
  // no further pass to play. The controller is built around ONE lesson's audio
  // and deliberately does not learn to load another: what comes next (the next
  // day, the next review session) is the page's question, and only the page can
  // answer it. So this reports the fact and stops.
  //
  // A page that hands off returns a promise that settles once it has (or has
  // found nothing to hand off to). Until then the keep-alive goes on playing,
  // and a destroy in that window parks it for the next lesson's controller
  // (tunatale-74yt; see parkKeepAlive).
  onHandsFreeEnd?: () => void | Promise<unknown>;
  /** The learner, or the browser, paused while a hand-off waited: it must not open by itself. */
  onHandOffOff?: () => void;
  /** Settles once the server answers for a recording; see lessonKeep.recordingBack. */
  recordingBack?: (url: string, here: () => boolean) => Promise<boolean | null>;
}

function getRefGroupKey(cue: Cue): string {
  // Refs without a target (narration) don't identify a shared entity, so each
  // such cue is its own group — otherwise adjacent-but-distinct narration cues
  // (lesson title + section title) would merge into one sentence-skip stop.
  if (!cue.ref || cue.ref.target_index == null) return `raw-${cue.index}`;
  return `${cue.ref.kind}-${cue.ref.target_index}`;
}

function buildRefGroups(cues: Cue[]): number[][] {
  if (cues.length === 0) return [];
  const groups: number[][] = [];
  let current: number[] = [cues[0].index];
  let currentKey = getRefGroupKey(cues[0]);

  for (let i = 1; i < cues.length; i++) {
    const key = getRefGroupKey(cues[i]);
    if (key === currentKey) {
      current.push(cues[i].index);
    } else {
      groups.push(current);
      current = [cues[i].index];
      currentKey = key;
    }
  }
  groups.push(current);
  return groups;
}

// Take-a-role tracks step by LINE, not by ref group (tunatale-h0q3.95). The
// backend gives a learner turn the same ref target as the other speaker's line
// before it, so ref groups made Next skip the learner's turn and Back land on
// the other speaker. A stop is one line with whatever cues it: a scene note; a
// name cue with the line or English prompt after it; a prompt (a scene label,
// the other speaker's line, or the English) with the learner's answer after
// it; a your-turn cue with the answer; the narrator's "Next" with the later
// line of a turn it cues (tunatale-h0q3.96); and, on tracks rendered before
// that, each later line of a multi-line turn from the start of its PAUSE (the
// previous line's end), so a step never skips the learner's chance to speak.
// Times are seconds.
// How far into a take-a-role stop Back restarts it instead of going back a
// line (tunatale-h0q3.103).
const ROLE_RESTART_S = 1.5;
const LEARNER_LINE = new Set(["answer", "answer_next"]);
const CUES_ANSWER = new Set(["your_turn", "prompt", "next"]);
const CUED_BY_NAME = new Set(["context", "prompt"]);
function roleLineStops(cues: Cue[], sectionIndex: number | null): number[] {
  const section = cues.filter(
    (c) => c.section_type === "take_role" && c.section_index === sectionIndex,
  );
  const stops: number[] = [];
  section.forEach((c, i) => {
    const prev = section[i - 1];
    if (prev && prev.role === "name" && CUED_BY_NAME.has(c.role)) return;
    if (prev && LEARNER_LINE.has(c.role) && CUES_ANSWER.has(prev.role)) return;
    if (prev && LEARNER_LINE.has(c.role) && LEARNER_LINE.has(prev.role)) {
      stops.push(prev.end_ms / 1000);
      return;
    }
    stops.push(c.start_ms / 1000);
  });
  return stops;
}

// The span Repeat replays on a take-a-role track (tunatale-dakx): the line stop
// the playhead is in, up to the next stop — so a learner turn repeats its cue,
// the pause to speak into, and the answer — or to the section's last line end.
// Null off a take-a-role line, where Repeat keeps to the cue.
interface RepeatSpan {
  index: number;
  start_ms: number;
  end_ms: number;
}
function roleRepeatSpan(cues: Cue[], cue: Cue, t: number): RepeatSpan | null {
  if (cue.section_type !== "take_role") return null;
  const stops = roleLineStops(cues, cue.section_index);
  let here = 0;
  while (here + 1 < stops.length && stops[here + 1] <= t) here++;
  const section = cues.filter(
    (c) => c.section_type === "take_role" && c.section_index === cue.section_index,
  );
  const next = stops[here + 1];
  return {
    index: cue.index,
    start_ms: Math.round(stops[here] * 1000),
    end_ms: next === undefined ? section[section.length - 1].end_ms : Math.round(next * 1000),
  };
}

// How far before the answer depth 2 turns back. `timeupdate` comes about four
// times a second, so a loop that waited for the answer's start would let the
// first quarter second of it out.
const ANSWER_LEAD_MS = 250;

// The spans Repeat steps through on a drill's prompt (tunatale-cggd): the cue
// alone, the pause to answer in as well, then the answer as well. Empty on every
// other line, a take-a-role turn included: there the whole turn is the one span.
function drillRepeatSpans(cues: Cue[], cue: Cue): RepeatSpan[] {
  if (cue.role !== "prompt" || cue.section_type === "take_role") return [];
  const answer = cues[cues.indexOf(cue) + 1];
  if (answer?.role !== "answer" || answer.section_index !== cue.section_index) return [];
  const pauseEnd = Math.max(cue.end_ms, answer.start_ms - ANSWER_LEAD_MS);
  return [cue.end_ms, pauseEnd, answer.end_ms].map((end_ms) => ({
    index: cue.index,
    start_ms: cue.start_ms,
    end_ms,
  }));
}

function findCueByIndex(cues: Cue[], index: number): Cue | undefined {
  return cues.find((c) => c.index === index);
}

function findGroupStart(
  groups: number[][],
  currentGroupIdx: number,
  direction: "next" | "prev",
): number | null {
  if (direction === "next" && currentGroupIdx < groups.length - 1) {
    const nextGroup = groups[currentGroupIdx + 1];
    return nextGroup[0];
  }
  if (direction === "prev" && currentGroupIdx > 0) {
    const prevGroup = groups[currentGroupIdx - 1];
    return prevGroup[0];
  }
  return null;
}

export function createPlaybackController(deps: Deps): PlaybackController {
  const audioEl = (deps.createAudio?.() ?? new Audio()) as HTMLAudioElement;
  // Short per-instance id, stamped on every trace line as `c=`. More than one
  // controller can be alive at once (a client-side navigation inits the
  // incoming one before tearing down the outgoing), and without this a log
  // cannot say which instance emitted a line. On the 2026-09-12 car log `hf`
  // went 1 -> 0 -> 1 with no handsfree: transition and no remount between
  // them — unreadable without an instance id, and three incompatible theories
  // fit the same bytes.
  const controllerId = Math.random().toString(36).slice(2, 6);
  // One signal for every audioEl listener, so teardown can drop them all.
  // destroy() used to remove only the document and window listeners, leaving a
  // dead controller still tracing play/pause/ended/timeupdate — and its
  // timeupdate handler still writing to the GLOBAL mediaSession metadata with
  // its own stale section title.
  const listenerAbort = new AbortController();
  // Every audioEl listener goes through this, so destroy() drops them all with
  // one abort() and no per-listener bookkeeping to forget.
  const onEl = (type: string, handler: (event: Event) => void) =>
    audioEl.addEventListener(type, handler, { signal: listenerAbort.signal });
  const storage = deps.storage ?? localStorage;
  const mediaSession =
    deps.mediaSession ?? (typeof navigator !== "undefined" ? navigator.mediaSession : undefined);
  const lessonId = deps.lessonId;
  const sectionUrlFn = deps.sectionUrl ?? ((id: string) => id);
  const audioSections = deps.audio.sections;

  // Seed the reactive track state from a plain const (not the $state itself) so
  // the initializers don't trip Svelte's state_referenced_locally warning.
  const initialCues: Cue[] | null = deps.audio.cues ?? null;
  let activeCues: Cue[] | null = $state(initialCues);
  let refGroups: number[][] = $state(initialCues ? buildRefGroups(initialCues) : []);
  let sectionTitles: Record<number, string> = $state(
    audioSections.reduce(
      (acc, s) => {
        acc[s.section_index] = s.title;
        return acc;
      },
      {} as Record<number, string>,
    ),
  );
  let activeSectionType: string | null = $state(
    initialCues && initialCues.length > 0 && initialCues[0].section_type
      ? initialCues[0].section_type
      : null,
  );

  let currentTime = $state(0);
  let playing = $state(false);
  let duration = $state(audioEl.duration || 0);
  let rate = $state(1);
  let enunciationRate = 1;
  let handsFree = $state(false);
  // The recording selectTrack last loaded. Plain: read only by the next selectTrack.
  let activeAudioId: string | null = null;
  // The take_role track selectTrack resolves to (setRoleTrack). Plain: it is
  // read only when a track is selected.
  let roleTrack: { role: string | null; englishCue: boolean; names: boolean } = {
    role: null,
    englishCue: false,
    names: false,
  };
  // Plain, not $state: nothing renders from it, it is only read on an advance.
  let skippedPasses: ReadonlySet<SectionType> = new Set();
  let dialogueRun = false;
  // Repeat lesson: where a hands-free run would complete, loop back to this
  // lesson's first pass instead (see the `ended` listener). Inert while
  // hands-free is off.
  let repeatLesson = $state(false);
  // Identity for the global-mediaSession ownership check above.
  const ownerToken = Symbol("playbackController");
  let repeatLatched = $state(false);
  // The cue captured when the latch engaged — pinned, never re-read from
  // currentCue, so the loop cannot drift onto the next sentence.
  //
  // ⚠️ HONEST LIMIT, measured by sabotage drill 2026-08-28: with the loop check
  // placed BEFORE the reactive currentTime copy (see the timeupdate listener),
  // re-reading currentCue here instead of pinning is behaviourally IDENTICAL —
  // currentCue is derived from the reactive copy, which is still one tick
  // stale at that point, so it resolves to this same cue. No behavioural test
  // can therefore guard the pin on its own, and none does: the suite guards
  // the ORDERING, and it guards the two defects TOGETHER. The pin is
  // defence-in-depth against someone later moving that check. Do not delete it
  // on the grounds that no test fails.
  // What Repeat loops: a cue's own span, or on a take-a-role track the whole
  // line stop it is in (tunatale-dakx). `index` is the cue's, for the trace.
  let latchedCue: RepeatSpan | null = null;
  // The depths of the drill prompt Repeat was set on, pinned with it: by the
  // next tap the playhead can be in the answer. Empty when the line has one.
  let depthSpans: RepeatSpan[] = [];
  let repeatDepth = $state<number | null>(null);
  // Browsers QUEUE the pause event, so destroy()'s own pause() fires the
  // listener AFTER src="" has reset currentTime to 0 — without this flag the
  // listener would overwrite the resume position destroy just saved.
  let destroyed = false;
  // Guard against pause/emptied events fired during a src swap in selectTrack.
  let swapping = false;
  let pendingSeek: number | null = null;
  let wasPlayingBeforeSwap = false;
  // A seek the user asked for before the recording's metadata arrived (a Read
  // tab tapped while it loads). The element takes the seek, but loadedmetadata
  // then applies the saved place or the swap's own seek over it, so it is kept
  // here and wins there (tunatale-fyhu item 4). A track change drops it.
  let metadataReady = false;
  let userSeek: number | null = null;
  // A ▶ tapped on the playing track before it has loaded: play once it has
  // (review of PR #528, F2). A pending swap carries the same intent itself.
  let playOnLoad = false;

  // The line under the playhead at *seconds*.
  function cueAt(seconds: number): Cue | null {
    const tMs = seconds * 1000;
    let best: Cue | null = null;
    for (const c of activeCues ?? []) {
      if (c.start_ms <= tMs) best = c;
      else break;
    }
    return best;
  }
  let currentCue = $derived(cueAt(currentTime));

  let currentSectionIndex = $derived(currentCue?.section_index ?? null);

  let currentSectionTitle = $derived.by(() => {
    if (currentSectionIndex === null) return "";
    return sectionTitles[currentSectionIndex] ?? "";
  });

  // Drives the Section ▶ button's disabled state. Only a track outside
  // SEQUENCE_STEP (or none: a legacy full-track lesson) has nowhere to go.
  let hasNextSection = $derived(activeSectionType !== null && SEQUENCE_STEP.has(activeSectionType));

  function updatePositionState() {
    if (mediaSession?.setPositionState) {
      try {
        mediaSession.setPositionState({
          duration: audioEl.duration || duration,
          playbackRate: audioEl.playbackRate || rate,
          position: audioEl.currentTime || currentTime,
        });
      } catch {
        // setPositionState can throw if called before metadata is set
      }
    }
  }

  function applyEnunciationRate() {
    if (enunciationRate === 1) return;
    if (!activeCues || activeCues.length === 0) return;
    const best = cueAt(currentTime);
    if (!best) return;
    // A slowed Speed is the Slow pass's, and nobody else's (the user's call,
    // 2026-09-29): Key Phrases and Natural play at natural speed even with
    // 0.9× / 0.8× picked, which a hands-free run used to slow too. English
    // lines are never slowed.
    const slowTrack = activeSectionType?.startsWith("slow_") ?? false;
    const targetRate = slowTrack && best.language_code !== "en" ? enunciationRate : 1;
    if (audioEl.playbackRate !== targetRate) {
      audioEl.playbackRate = targetRate;
    }
  }

  function doSeek(time: number) {
    // Pre-metadata duration is NaN/0 — don't clamp every seek to 0 then.
    const max =
      Number.isFinite(audioEl.duration) && audioEl.duration > 0 ? audioEl.duration : Infinity;
    audioEl.currentTime = Math.max(0, Math.min(time, max));
    updatePositionState();
  }

  // Per-lesson resume: read the saved position now, but APPLY it only when
  // loadedmetadata delivers the real duration. Restoring at init raced the
  // scrubber (max still 1, value clamped) so the thumb showed the resume
  // position as the track start and back-scrubbing clamped to it.
  const savedResumeRaw = storage.getItem(`tt-resume-${lessonId}`);
  let pendingResume: number | null = null;
  let pendingResumeSection: string | null = null;
  if (savedResumeRaw !== null) {
    try {
      const parsed = JSON.parse(savedResumeRaw);
      if (typeof parsed === "object" && parsed !== null) {
        pendingResumeSection = parsed.section ?? null;
        const pos = Number(parsed.position);
        if (Number.isFinite(pos) && pos > 0) pendingResume = pos;
      } else if (typeof parsed === "number" && Number.isFinite(parsed) && parsed > 0) {
        pendingResume = parsed;
        pendingResumeSection = null;
      }
    } catch {
      // Malformed value — discard
    }
  }
  let lastSavedPosition = pendingResume ?? 0;

  // On-device Media Session trace (mediaTrace.ts). Every interesting event in
  // this controller funnels through here, so the recorded line always carries
  // the same context: hands-free mode, active section, and playhead.
  function trace(event: string, extra = ""): void {
    mediaTrace(
      `${event} c=${controllerId} hf=${handsFree ? 1 : 0} section=${activeSectionType ?? "-"} t=${audioEl.currentTime.toFixed(1)}${extra ? " " + extra : ""}`,
    );
  }

  // Where a step action left the playhead (owner, 2026-12-20). The car's
  // buttons, the phone's and "Hey Google" all arrive as the same four actions,
  // so `from` (the line the step logic read, `currentCue`) and `to` (the line
  // under the playhead now, read off the element, since `currentTime` waits
  // for the next timeupdate) are what a drive's log is checked against. A
  // pass step names its new track in `section=`.
  function stepped(action: string, from: Cue | null, before: number): void {
    // A pass step swaps the recording and seeks only once it has loaded, so
    // where it lands is not known yet: say so rather than name the old line.
    if (swapping) {
      trace(`landed:${action}`, `moved=swap from=${from ? from.index : "-"} to=new-track`);
      return;
    }
    const to = cueAt(audioEl.currentTime);
    const label = (c: Cue | null) => (c ? `${c.index}:${c.role}` : "-");
    const text = (to?.written ?? to?.text ?? "").replace(/"/g, "'").slice(0, 40);
    trace(
      `landed:${action}`,
      `moved=${audioEl.currentTime === before ? 0 : 1} from=${label(from)} to=${label(to)} text="${text}"`,
    );
  }
  function step(action: string, run: () => void): void {
    trace(`action:${action}`);
    const from = currentCue;
    const before = audioEl.currentTime;
    run();
    stepped(action, from, before);
  }

  // "Hey Google, previous" arrives as seekto(0) and, 1 ms later, previoustrack
  // (the owner's voice log, 2026-12-20, tunatale-3jez). A car or phone button
  // sends previoustrack alone. That seek is Assistant's own idea of "previous",
  // so the playhead goes back to where it was and the step lands on the line
  // the button would. A seek to 0 with nothing behind it is a scrub bar's.
  const ASSISTANT_SEEK_MS = 100;
  let seekedToStart: { from: number; at: number } | null = null;
  function undoAssistantSeek(): void {
    const seek = seekedToStart;
    seekedToStart = null;
    if (seek === null || performance.now() - seek.at > ASSISTANT_SEEK_MS) return;
    doSeek(seek.from);
    // The step reads the line off `currentTime`, which a timeupdate may have moved to 0.
    currentTime = seek.from;
  }

  // Every play() in this controller goes through here. A browser that blocks
  // autoplay REJECTS rather than throwing, and the hand-off between lessons
  // plays with no user gesture directly behind it. Unhandled, a rejection is a
  // console error on a path the user experiences simply as "it didn't start";
  // swallowed silently, it was invisible in the on-device trace too — the
  // 2026-09-27 drive ended in silence at a hand-off and the log could not say
  // whether play() had been refused (tunatale-yoj4). So it is caught AND
  // recorded, with `via` naming the call site.
  function startPlay(via: string): void {
    const started = audioEl.play();
    if (started && typeof started.catch === "function") {
      started.catch((err: unknown) => {
        trace("play:rejected", `via=${via} err=${String(err)}`);
        // Nothing is playing, so the keep-alive must not go on claiming the
        // session. Except mid-swap: a play() aborted by the new load is
        // followed by the swap's own play(), and stopping here would open the
        // very gap the keep-alive exists to close. Nor while the recording that
        // did not load is waited for: the wait began a moment before this. Nor while
        // something outside holds the sound: its end is heard through the keep-alive.
        if (!swapping && !waiting && interrupted === null) keepAlive.stop();
      });
    }
  }

  // Playing exactly while this controller means to be playing: started with the
  // lesson audio, kept across every track swap, stopped at every real stop
  // (tunatale-bibo; the mechanism is in keepAlive.ts).
  //
  // Resolved on first use, not at construction: the previous lesson's controller
  // parks its keep-alive when it is destroyed mid hand-off, and that can happen
  // after this one is built. Adopting it keeps the media session alive across
  // the navigation (tunatale-74yt).
  let ownKeepAlive: KeepAlive | null = null;
  function resolveKeepAlive(): KeepAlive {
    if (ownKeepAlive) return ownKeepAlive;
    const adopted = deps.keepAlive ? null : adoptParkedKeepAlive();
    if (deps.keepAlive) {
      ownKeepAlive = deps.keepAlive;
    } else if (adopted) {
      adopted.reportTo((event) => trace(event));
      trace("ka:adopted");
      ownKeepAlive = adopted;
    } else {
      ownKeepAlive = createKeepAlive({ onEvent: (event) => trace(event) });
    }
    ownKeepAlive.onOutside((on) => {
      if (!on) callOff("outside");
      else if (interrupted) {
        const again = interrupted;
        interrupted = null;
        trace("wait:on");
        again();
      }
    });
    return ownKeepAlive;
  }
  const keepAlive = {
    start: () => resolveKeepAlive().start(),
    stop: () => resolveKeepAlive().stop(),
  };
  /** Play from where it is; a recording that failed is loaded again first. */
  function playOrReload(via: string): void {
    if (audioEl.error) reload();
    else startPlay(via);
  }

  // What hands-free waits for (tunatale-h0q3.126, .128), one rule for both: the silent
  // sound plays, the wait ends by itself when the thing arrives, any pause calls it off.
  // The next lesson: set while the page's hand-off promise is unsettled.
  let handOffPending = false;
  // Counts hand-offs, so that an older one ending changes nothing.
  let handOffs = 0;
  // A recording that did not load.
  let waiting = $state(false);
  let waits = 0;
  // What an outside pause called off, to take up again if whoever paused plays on.
  let interrupted: (() => void) | null = null;

  function dropHandOff(by: string): void {
    trace("wait:off", `lesson by=${by}`);
    handOffs++;
    handOffPending = false;
    deps.onHandOffOff?.();
  }

  /** A recording is on its way that will play by itself once it is here. */
  const loadingToPlay = () =>
    (!metadataReady && playing) || (swapping && wasPlayingBeforeSwap) || playOnLoad;

  /** Nothing starts by itself any more: not the next lesson, not a recording still to load. */
  function callOff(by: string): void {
    interrupted = null;
    if (handOffPending) {
      dropHandOff(by);
      interrupted = handOver;
    }
    if (waiting || loadingToPlay()) {
      trace("wait:off", `${waiting ? "recording" : "loading"} by=${by}`);
      waits++;
      waiting = false;
      // The element's own pause event is swallowed during a swap: this is what holds it.
      wasPlayingBeforeSwap = false;
      playOnLoad = false;
      playing = false;
      interrupted = () => playOrReload("resume");
      // The browser does not know a recording that has not loaded yet: a call or a prompt
      // pauses the silent sound alone, and the recording would start out loud when it lands
      // (tunatale-h0q3.129).
      if (!metadataReady) audioEl.pause();
    }
    if (interrupted === null) return;
    if (mediaSession) mediaSession.playbackState = "paused";
    if (by !== "outside") {
      interrupted = null;
      keepAlive.stop();
    }
  }

  /** The page's hand-off, from here until it has opened the next lesson or found none. */
  function handOver(): void {
    const handOff = deps.onHandsFreeEnd?.();
    if (!(handOff instanceof Promise)) {
      keepAlive.stop();
      return;
    }
    const mine = ++handOffs;
    handOffPending = true;
    const settle = () => {
      if (mine !== handOffs) return; // called off, or another one has begun
      handOffPending = false;
      // Destroyed: the keep-alive is parked and belongs to the next lesson.
      // Playing again: this controller still needs it.
      if (!destroyed && audioEl.paused) keepAlive.stop();
    };
    handOff.then(settle, settle);
  }

  /** Load the selected recording again where it was, and play. A failed one plays only like this. */
  function reload(): void {
    waits++;
    waiting = false;
    pendingSeek ??= audioEl.currentTime;
    swapping = true;
    metadataReady = false;
    wasPlayingBeforeSwap = true;
    playing = true;
    const url = audioEl.src;
    audioEl.src = url; // assigning it is what loads it again
    startPlay("reload");
  }

  async function reloadWhenBack(): Promise<void> {
    if (!deps.recordingBack) return;
    const mine = ++waits;
    waiting = true;
    playing = true; // a line tapped while paused: the button must say Pause, as for any wait
    keepAlive.start();
    const there = await deps.recordingBack(audioEl.src, () => mine === waits && !destroyed);
    if (there === null || mine !== waits) return;
    trace("wait:recording", `there=${there ? 1 : 0}`);
    if (there) reload();
    else callOff("refused");
  }

  // Audio event listeners
  onEl("timeupdate", () => {
    // The loop check runs BEFORE the playhead is copied into the reactive
    // currentTime: a latch-seek must land in the reactive, or a derived read
    // (currentCue) would resolve from the pre-loop position and, past the
    // pinned cue's end, report the NEXT sentence.
    latchLoopCheck();
    currentTime = audioEl.currentTime;
    applyEnunciationRate();
    if (pendingResume === null && Math.abs(audioEl.currentTime - lastSavedPosition) >= 5) {
      saveResume();
    }
  });
  onEl("loadedmetadata", () => {
    duration = audioEl.duration;
    if (pendingResume !== null) {
      const applies = pendingResumeSection === null || pendingResumeSection === activeSectionType;
      if (applies && pendingResume < audioEl.duration) {
        audioEl.currentTime = pendingResume;
        currentTime = pendingResume;
        if (pendingSeek !== null) pendingSeek = pendingResume;
      }
      pendingResume = null;
    }
    metadataReady = true;
    if (userSeek !== null) {
      if (pendingSeek !== null) pendingSeek = userSeek;
      else {
        doSeek(userSeek);
        currentTime = userSeek;
      }
      userSeek = null;
    }
    if (playOnLoad) {
      playOnLoad = false;
      startPlay("jump");
    }
    if (pendingSeek !== null) {
      doSeek(pendingSeek);
      pendingSeek = null;
      swapping = false;
      if (wasPlayingBeforeSwap) {
        startPlay("swap");
        wasPlayingBeforeSwap = false;
      }
    }
    updatePositionState();
  });
  onEl("play", () => {
    trace("el:play");
    // This lesson plays again: a next one still waited for must not cut in.
    interrupted = null;
    if (handOffPending) dropHandOff("play");
    keepAlive.start();
    playing = true;
    if (mediaSession) mediaSession.playbackState = "playing";
  });
  onEl("pause", () => {
    trace("el:pause", `swapping=${swapping ? 1 : 0}`);
    if (destroyed || swapping) return;
    // Held by an outside pause: this is the event of that pause, not a second one, and
    // what goes on when it ends must stay (tunatale-h0q3.129).
    const held = interrupted !== null;
    if (!audioEl.ended && !held) callOff("pause");
    playing = false;
    saveResume();
    if (mediaSession) mediaSession.playbackState = "paused";
    updatePositionState();
    // A track that played to its end fires pause and THEN ended, and a
    // hands-free run swaps to the next pass from the ended handler. Stopping
    // here would leave the page with no player for exactly that swap, so the
    // end of a track is left for `ended` to decide.
    if (!audioEl.ended && !held) keepAlive.stop();
  });
  // Starvation and failure. Without these a track that has started and then
  // run dry looks, in the trace, exactly like one that is playing: the
  // 2026-10-01 screen-off log showed a section change as plain el:play while
  // the user heard it stall (tunatale-bibo). A seek fires the same pair on
  // every step of a scrub, which would push the lines that matter out of the
  // trace's ring, so a seek's own are skipped and el:playing is logged only
  // after an el:waiting.
  let starved = false;
  onEl("waiting", () => {
    if (audioEl.seeking) return;
    starved = true;
    trace("el:waiting");
  });
  onEl("playing", () => {
    if (!starved) return;
    starved = false;
    trace("el:playing");
  });
  onEl("error", () => {
    trace("el:error", `code=${audioEl.error?.code ?? "-"}`);
    if (playing || wasPlayingBeforeSwap || playOnLoad) void reloadWhenBack();
  });
  onEl("ratechange", () => {
    rate = audioEl.playbackRate;
    updatePositionState();
  });
  onEl("ended", () => {
    trace("el:ended");
    // A latched loop over the LAST sentence of a track never sees a timeupdate
    // past the end, so "ended" is its only signal — and seeking alone would
    // leave the element paused at the cue start. The latch would go silent
    // exactly where drilling one line matters most, so resume playback.
    if (latchLoopCheck()) {
      startPlay("latch");
      return;
    }
    // Hands-free: advance to the next pass of the sequence (shared with the
    // Section ▶ button — see advanceHandsFreePass). MUST run BEFORE
    // `playing = false` below: selectTrack captures wasPlayingBeforeSwap =
    // playing to decide whether to resume after the swap; if it ran after that
    // assignment the resume would be lost and the next pass would load and sit
    // silent (looking exactly like "hands-free doesn't work"). A pass of the
    // sequence is fully handled by the helper and returns from here.
    //
    // Every English track is the EN step (SEQUENCE_STEP), so a VARIANT picked
    // while hands-free is on is an override that takes the EN pass's place and
    // completes the run the same way (the user's call, 2026-09-29, replacing
    // the 2026-09-23 loop-back to the key phrases). Anything else falls
    // through to the plain end-of-track state.
    //
    // Repeat lesson changes only this automatic end: where the run would
    // complete, it starts this lesson's sequence again. ▶ / hold-⏩ still hand
    // off (nextSectionAction does not come through here), which keeps the car
    // a way out of the loop. A lesson with no pass at all has nothing to loop
    // to and falls through to the plain stop — never a hand-off.
    if (handsFree && activeSectionType !== null) {
      const step = SEQUENCE_STEP.get(activeSectionType);
      if (step !== undefined) {
        if (!repeatLesson || nextPassAfter(step) !== undefined) {
          advanceHandsFreePass(step);
          return;
        }
        if (restartHandsFreeSequence()) return;
      }
    }
    playing = false;
    // Forward was pressed during this pass, and the next lesson is still waited for.
    if (!handOffPending) keepAlive.stop();
    if (mediaSession) mediaSession.playbackState = "none";
    updatePositionState();
  });

  audioEl.preload = "metadata";
  // Only when there IS a full-lesson file. Track mode passes null, and a src
  // of "null"/"" here would be the source the user presses play against.
  if (deps.audioUrl !== null) {
    audioEl.src = deps.audioUrl;
  }

  // MediaSession wiring
  if (mediaSession) {
    const ms = mediaSession;
    claimMediaSession(ownerToken);
    try {
      ms.metadata = new MediaMetadata({
        title: deps.lessonTitle || "",
        // Intentional initial-value read (untrack): this seeds the metadata once
        // at init; the timeupdate listener below keeps the artist fresh.
        artist: untrack(() => currentSectionTitle) || "",
        artwork: MEDIA_ARTWORK,
      });
    } catch {
      // MediaMetadata not available (jsdom, some browsers)
    }

    // Refresh metadata when section changes
    // ⚠️ Tracked LOCALLY, not read back off `ms.metadata`. The old guard was
    // `if (ms.metadata && ms.metadata.artist !== newTitle)`, which made a wipe
    // PERMANENT: once metadata was null the condition was false forever and no
    // section change could repopulate it. That is the half that turned a 1ms
    // race into a display blank for the whole life of the page.
    let lastArtist: string | null = null;
    onEl("timeupdate", () => {
      const newTitle = currentSectionTitle;
      if (ms.metadata !== null && newTitle === lastArtist) return;
      try {
        ms.metadata = new MediaMetadata({
          title: deps.lessonTitle,
          artist: newTitle,
          artwork: MEDIA_ARTWORK,
        });
        lastArtist = newTitle;
      } catch {
        // MediaMetadata not available
      }
    });

    // Each registration is its own try/catch: browsers throw for actions they
    // do not support, and one unsupported action must not abort the ones after
    // it. A refusal is worth a trace line — that fact is exactly the data this
    // log exists to capture.
    try {
      ms.setActionHandler("play", () => {
        trace("action:play");
        playOrReload("action");
      });
    } catch {
      trace("refused:play");
    }
    try {
      ms.setActionHandler("pause", () => {
        trace("action:pause");
        callOff("pause");
        audioEl.pause();
      });
    } catch {
      trace("refused:pause");
    }
    // The car's buttons (tunatale-l7yc, the user's call after the 2026-09-23
    // drive): "sentences with seek and sections fast forward". The head unit's
    // seek buttons send next/previoustrack; holding them sends
    // seekforward/seekbackward. The mapping is deliberately the SAME with
    // hands-free on or off — one that flips with the mode cannot be learned by
    // feel while driving. No button jumps a blind ±10s: that landed mid-word
    // (measured +9.35s / -10.6s with a ~0.6s stall), and seekto covers scrubbing
    // wherever a scrub bar exists.
    //
    // Pass stepping is the Section ▶ path, so fast-forward from the EN step
    // hands off to the next lesson. On a legacy full-track lesson or a track
    // outside the sequence, the cue-level section walk does the stepping.
    try {
      ms.setActionHandler("seekbackward", () =>
        step("seekbackward", () => {
          if (sectionStepping()) {
            prevSectionAction();
          } else {
            prevSection();
          }
        }),
      );
    } catch {
      trace("refused:seekbackward");
    }
    try {
      ms.setActionHandler("seekforward", () =>
        step("seekforward", () => {
          if (sectionStepping()) {
            nextSectionAction();
          } else {
            nextSection();
          }
        }),
      );
    } catch {
      trace("refused:seekforward");
    }
    try {
      ms.setActionHandler("previoustrack", () => {
        undoAssistantSeek();
        step("previoustrack", prevCueAction);
      });
    } catch {
      trace("refused:previoustrack");
    }
    try {
      ms.setActionHandler("nexttrack", () => step("nexttrack", nextCueAction));
    } catch {
      trace("refused:nexttrack");
    }
    try {
      ms.setActionHandler("seekto", (details) => {
        trace("action:seekto", `seekTime=${details.seekTime}`);
        if (details.seekTime != null) {
          seekedToStart =
            details.seekTime === 0 ? { from: audioEl.currentTime, at: performance.now() } : null;
          doSeek(details.seekTime);
        }
      });
    } catch {
      trace("refused:seekto");
    }

    updatePositionState();
    // String(), not a bare .slice: this line runs on EVERY mount, trace on or
    // off, so a navigator without userAgent (a test stub built by spread — see
    // withMediaSessionNavigator) must not be able to throw out of player setup.
    // `src=` FIRST, before the unbounded user agent, so it survives any later
    // truncation of the line. "unknown" rather than a guessed default: a car
    // head unit, a headset and the notification shade are indistinguishable
    // here, and on 2026-09-12 that ambiguity got a car log read as phone
    // testing. Declared via `?mediatrace=on&src=car`.
    trace(
      `mediasession-ready src=${mediaTraceSource() || "unknown"} ua=${String(navigator.userAgent).slice(0, 120)}`,
    );
  }

  const RESUME_KEY = `tt-resume-${lessonId}`;

  function saveResume() {
    // While a restore is still pending (metadata never arrived), position 0
    // is meaningless — writing it would clobber the real saved spot.
    if (pendingResume !== null) return;
    storage.setItem(
      RESUME_KEY,
      JSON.stringify({ section: activeSectionType, position: audioEl.currentTime }),
    );
    lastSavedPosition = audioEl.currentTime;
  }

  // Saving without a pause: a hard refresh never fires pause, so store the
  // spot on tab-hide (mobile refresh / app switch) and pagehide (desktop).
  // beforeunload is deliberately NOT used — unreliable on mobile Safari.
  function onVisibilityChange() {
    // When the page was hidden is the first thing a lock-screen log is read
    // for, and no other line says it.
    trace(`vis:${document.visibilityState}`);
    if (document.visibilityState === "hidden") {
      saveResume();
    }
  }
  function onPageHide() {
    saveResume();
  }
  document.addEventListener("visibilitychange", onVisibilityChange);
  window.addEventListener("pagehide", onPageHide);

  // --- Section navigation ---

  function nextSection(): void {
    cancelRepeatLatch("nextSection");
    if (!activeCues) return;
    if (currentSectionIndex === null) {
      const firstCue = activeCues.find((c) => c.section_index != null);
      if (firstCue) {
        doSeek(firstCue.start_ms / 1000);
      }
      return;
    }
    const firstCueAfter = activeCues.find(
      (c) => c.section_index != null && c.section_index > currentSectionIndex!,
    );
    if (firstCueAfter) {
      doSeek(firstCueAfter.start_ms / 1000);
    }
  }

  function prevSection(): void {
    cancelRepeatLatch("prevSection");
    if (!activeCues) return;
    if (currentSectionIndex === null) {
      doSeek(0);
      return;
    }
    if (currentSectionIndex <= 0) return;
    const targetSection = currentSectionIndex - 1;
    const firstCueInTarget = activeCues.find((c) => c.section_index === targetSection);
    if (firstCueInTarget) {
      doSeek(firstCueInTarget.start_ms / 1000);
    }
  }

  function restartSection(): void {
    cancelRepeatLatch("restartSection");
    if (!activeCues) return;
    if (currentSectionIndex === null) {
      doSeek(0);
      return;
    }
    const firstCueInSection = activeCues.find((c) => c.section_index === currentSectionIndex);
    if (firstCueInSection) {
      doSeek(firstCueInSection.start_ms / 1000);
    }
  }

  // Section ▶ button (tunatale-0w2w). A TRACK-level advance through
  // HANDS_FREE_SEQUENCE, with hands-free on or off (the user's call,
  // 2026-09-21). Cue-level seeks cannot cross a section boundary in track mode
  // (every per-track cue carries section_index 0), hence selectTrack. English
  // variants all sit at the EN step, so ▶ from any of them hands off.
  function nextSectionAction(): void {
    cancelRepeatLatch("nextSectionAction");
    if (activeSectionType === null) return;
    const step = SEQUENCE_STEP.get(activeSectionType);
    if (step === undefined) return;
    advanceHandsFreePass(step);
  }

  // Section ◀ for the headset/car rewind (tunatale-y34g, moved to seekbackward
  // by l7yc): the previous pass in HANDS_FREE_SEQUENCE this lesson has, from
  // its start. On the first pass there is nowhere back to go, so it restarts
  // that pass — a "previous" that silently does nothing is the bug being
  // fixed. selectTrack keeps the play/pause state across the swap.
  function prevSectionAction(): void {
    cancelRepeatLatch("prevSectionAction");
    const step = SEQUENCE_STEP.get(activeSectionType!)!;
    const prev = HANDS_FREE_SEQUENCE.slice(0, step).findLast(passIsPlayable);
    if (prev === undefined) {
      doSeek(0);
      return;
    }
    selectTrack(prev, null, true);
  }

  // Whether the car's fast-forward/rewind step by PASS (tunatale-l7yc). Only in
  // track mode — every section carrying its own cues, the same test LessonPlayer uses
  // to pick track mode — and only on a track in the sequence. A legacy
  // full-track lesson also seeds activeSectionType, so checking that alone
  // would swap it onto a cue-less section track; there, and on an
  // out-of-sequence track, the cue-level section walk still works.
  const trackMode =
    audioSections.length > 0 && audioSections.every((s) => (s.cues?.length ?? 0) > 0);
  function sectionStepping(): boolean {
    return trackMode && hasNextSection;
  }

  // --- Ref-group cue stepping ---

  function findCurrentGroupIdx(): number {
    const cueIndex = currentCue?.index ?? -1;
    for (let i = 0; i < refGroups.length; i++) {
      if (refGroups[i].includes(cueIndex)) return i;
    }
    return -1;
  }

  // A take-a-role step: the stop after (or before) the one the playhead is in.
  // Back restarts the current stop from its cue once the playhead is more than
  // ROLE_RESTART_S past its start, as a music player restarts the song
  // (tunatale-h0q3.103); a Back pressed before that goes to the previous stop.
  // Returns false when the current cue is not a take-a-role line, so the caller
  // falls back to ref-group stepping.
  function stepRoleLine(direction: 1 | -1): boolean {
    if (currentCue?.section_type !== "take_role") return false;
    const stops = roleLineStops(activeCues!, currentCue.section_index);
    const t = audioEl.currentTime + 0.001;
    let here = -1;
    while (here + 1 < stops.length && stops[here + 1] <= t) here++;
    const restart = direction === -1 && here >= 0 && t - stops[here] > ROLE_RESTART_S;
    const target = restart ? stops[here] : stops[here + direction];
    if (target !== undefined) doSeek(target);
    return true;
  }

  function nextCueAction(): void {
    cancelRepeatLatch("nextCue");
    if (stepRoleLine(1)) return;
    const groupIdx = findCurrentGroupIdx();
    if (groupIdx < 0) return;
    const nextCueIndex = findGroupStart(refGroups, groupIdx, "next");
    if (nextCueIndex == null) return;
    const targetCue = findCueByIndex(activeCues!, nextCueIndex);
    if (targetCue) {
      doSeek(targetCue.start_ms / 1000);
    }
  }

  function prevCueAction(): void {
    cancelRepeatLatch("prevCue");
    if (stepRoleLine(-1)) return;
    const groupIdx = findCurrentGroupIdx();
    if (groupIdx < 0) return;
    const prevCueIndex = findGroupStart(refGroups, groupIdx, "prev");
    if (prevCueIndex == null) return;
    const targetCue = findCueByIndex(activeCues!, prevCueIndex);
    if (targetCue) {
      doSeek(targetCue.start_ms / 1000);
    }
  }

  // --- Track selection (B2) ---

  function selectTrack(
    sectionType: string,
    seekRef: CueRef | null = null,
    fromStart = false,
  ): void {
    cancelRepeatLatch("selectTrack");
    const section = sectionFor(sectionType);
    if (!section) return;

    // Where to land in the new track: an explicit seekRef (a transcript ▶ tap)
    // wins; otherwise preserve the current line's position across the swap.
    // fromStart bypasses both: advancing a hands-free pass must start at the
    // BEGINNING of the next track (at `ended` the current cue is the last
    // line, so position-preservation would land at the END of the next pass).
    // An implicit "drill" ref is an item number in ONE recording: the affix
    // drill and each take-a-role track count their items from 0, so carrying
    // one into another track lands mid-track on an unrelated item (review of
    // PR #520, R1). It is kept only when the same recording is reselected.
    let prevRef: CueRef | null = null;
    if (!fromStart) {
      const implicit = currentCue?.ref ?? null;
      const sameRecording = section.audio_id === activeAudioId;
      prevRef = seekRef ?? (implicit?.kind === "drill" && !sameRecording ? null : implicit);
    }

    // Guard: prevent the browser's pause/emptied events from clobbering resume.
    // Capture the *intent* to resume from `playing`, not `!audioEl.paused`: a
    // rapid second swap (quickly toggling setting chips) re-enters here after
    // the first `src` assignment has already paused the element, so reading the
    // element would see paused=true and lose the resume — stranding the player
    // paused with `playing` stuck true and no way to recover but a refresh.
    // `playing` holds the pre-swap state because the swapping guard swallows the
    // intervening pause events. It holds while a recording that did not load is
    // waited for, too: another track picked then plays instead of it.
    waits++;
    waiting = false;
    swapping = true;
    wasPlayingBeforeSwap = playing;

    // Swap the audio source.
    audioEl.src = sectionUrlFn(section.audio_id);
    activeAudioId = section.audio_id;
    metadataReady = false;
    userSeek = null;
    playOnLoad = false;

    // Swap the active cue list + rebuild derived state.
    const newCues = section.cues ?? null;
    activeCues = newCues;
    refGroups = newCues ? buildRefGroups(newCues) : [];
    activeSectionType = sectionType;

    // Rebuild sectionTitles so section-title narration cues stay correct.
    sectionTitles = audioSections.reduce(
      (acc, s) => {
        acc[s.section_index] = s.title;
        return acc;
      },
      {} as Record<number, string>,
    );

    // Find the matching cue by ref.kind + target_index for position preservation.
    if (prevRef && newCues && newCues.length > 0) {
      const match = newCues.find(
        (c) => c.ref && c.ref.kind === prevRef.kind && c.ref.target_index === prevRef.target_index,
      );
      if (match) {
        pendingSeek = match.start_ms / 1000;
      } else {
        pendingSeek = 0;
      }
    } else {
      pendingSeek = 0;
    }
    // The seek is applied inside the loadedmetadata handler.
  }

  // The section a type plays. Every type but take_role has one; a lesson has a
  // take_role section per (character, cue form, names), and plays the one
  // setRoleTrack chose, or its first when that one is missing.
  function sectionFor(sectionType: string) {
    const ofType = audioSections.filter((s) => s.section_type === sectionType);
    return (
      ofType.find(
        (s) =>
          s.role === roleTrack.role &&
          !!s.english_cue === roleTrack.englishCue &&
          !!s.names === roleTrack.names,
      ) ?? ofType[0]
    );
  }

  // The canonical section a transcript ref plays from: key phrases from the
  // key_phrases track, dialogue lines from natural_speed. Stable regardless of
  // the phase/variant currently selected, so the ▶ buttons always show.
  function canonicalSection(ref: CueRef): string {
    return ref.kind === "key_phrase" ? "key_phrases" : "natural_speed";
  }

  function findCueInSection(sectionType: string, ref: CueRef): Cue | null {
    const section = audioSections.find((s) => s.section_type === sectionType);
    return (
      section?.cues?.find(
        (c) => c.ref && c.ref.kind === ref.kind && c.ref.target_index === ref.target_index,
      ) ?? null
    );
  }

  // For button visibility: is there audio for this transcript ref at all?
  function findPlayableCue(ref: CueRef): Cue | null {
    const section = audioSections.find((s) => s.section_type === canonicalSection(ref));
    if (!section?.cues) {
      // Legacy lesson (pre per-section cues): the section rows carry no
      // manifests, but the full-track manifest spans every section — resolve
      // ▶ against it. playRef then seeks in place via its activeCues branch,
      // so the player never switches to a cue-less section track.
      return (
        initialCues?.find(
          (c) => c.ref && c.ref.kind === ref.kind && c.ref.target_index === ref.target_index,
        ) ?? null
      );
    }
    return findCueInSection(canonicalSection(ref), ref);
  }

  // Play a transcript ref (a per-line ▶). If the ref lives in the current track
  // (e.g. tapping a dialogue line while a dialogue variant is active), just seek
  // there — no track change, preserving the chosen variant. Otherwise switch to
  // the ref's canonical section and seek to it.
  function playRef(ref: CueRef): void {
    cancelRepeatLatch("playRef");
    const here =
      activeCues?.find(
        (c) => c.ref && c.ref.kind === ref.kind && c.ref.target_index === ref.target_index,
      ) ?? null;
    if (here) {
      userSeekTo(here.start_ms / 1000);
      playOrReload("jump");
      return;
    }
    if (findCueInSection(canonicalSection(ref), ref)) {
      selectTrack(canonicalSection(ref), ref);
      wasPlayingBeforeSwap = true;
    }
  }

  function playCue(sectionType: string, cue: Cue): void {
    if (activeSectionType !== sectionType) {
      selectTrack(sectionType, cue.ref);
      wasPlayingBeforeSwap = true;
    } else cancelRepeatLatch("playCue");
    userSeekTo(cue.start_ms / 1000);
    if (metadataReady || audioEl.error) playOrReload("jump");
    else if (pendingSeek !== null) wasPlayingBeforeSwap = true;
    else playOnLoad = true;
  }

  function userSeekTo(time: number): void {
    doSeek(time);
    userSeek = metadataReady ? null : time;
  }

  // --- Repeat ---

  function repeatSpan(cue: Cue): RepeatSpan {
    return roleRepeatSpan(activeCues!, cue, audioEl.currentTime + 0.001) ?? cue;
  }

  function repeatCue(): void {
    const cue = currentCue;
    if (!cue) return;
    doSeek(repeatSpan(cue).start_ms / 1000);
  }

  // --- Latching repeat (tunatale-b23x) ---

  // `by` names the action, for the trace only (tunatale-b2mn): a second tap on
  // Repeat was seen RE-ENGAGING on Android, meaning something cleared the latch
  // between taps, and jsdom does not reproduce it. A device log with
  // ?mediatrace=on now names that something. Silent when nothing was latched,
  // so ordinary navigation does not flood the trace.
  function cancelRepeatLatch(by: string): void {
    if (repeatLatched) trace("latch:off", `by=${by}`);
    repeatLatched = false;
    latchedCue = null;
    repeatDepth = null;
  }

  // Shared by the timeupdate and ended listeners — the condition is the same
  // and seek is the whole payload. The ended path is a real case: a latched
  // LAST sentence of a track may never see another timeupdate past its end.
  // Returns whether it actually looped, which is what lets the ended listener
  // resume playback WITHOUT making every track ending restart itself.
  function latchLoopCheck(): boolean {
    if (!repeatLatched || !latchedCue) return false;
    if (audioEl.currentTime * 1000 < latchedCue.end_ms) return false;
    doSeek(latchedCue.start_ms / 1000);
    return true;
  }

  // On a drill's prompt, successive taps go through its depths before "off"
  // (tunatale-cggd); everywhere else it is on, then off.
  function toggleRepeatLatch(): void {
    if (repeatLatched) {
      const deeper = repeatDepth === null ? undefined : depthSpans[repeatDepth];
      if (deeper) latchOnto(deeper, repeatDepth! + 1);
      else cancelRepeatLatch("toggle");
      return;
    }
    // Engaging pins the CURRENT cue — captured once, never re-read on a tick,
    // or the loop would start drilling the NEXT sentence the moment playback
    // crosses into it.
    const cue = currentCue;
    if (!cue) return;
    depthSpans = drillRepeatSpans(activeCues!, cue);
    if (depthSpans.length) latchOnto(depthSpans[0], 1);
    else latchOnto(repeatSpan(cue), null);
  }

  function latchOnto(span: RepeatSpan, depth: number | null): void {
    latchedCue = span;
    repeatDepth = depth;
    repeatLatched = true;
    trace("latch:on", `cue=${span.index} depth=${depth ?? "-"}`);
    // Engaging is itself the first repetition: rewind the sentence (or turn).
    doSeek(span.start_ms / 1000);
  }

  // --- Hands-free advance (shared by `ended` and Section ▶) ---

  // Move the hands-free playback to the next pass of HANDS_FREE_SEQUENCE,
  // starting from the beginning of that track. Extracted so the Section ▶
  // button reuses the EXACT path the auto-advance takes on `ended` — one code
  // path, one test surface. Skipped passes are skipped the same way: the next
  // pass is found over the sections this lesson actually has, and
  // selectTrack no-ops on a missing section, so advancing blindly to idx + 1
  // would leave the same track selected and then play() it — an ended element
  // restarts, so the pass would repeat forever with no escape but the
  // transport.
  //
  // Reaching the end (nothing left to play) makes the run COMPLETE: the state
  // below is settled BEFORE onHandsFreeEnd, so a handler that navigates cannot
  // observe a half-updated controller.
  //
  // `idx` is the current position in HANDS_FREE_SEQUENCE, resolved by the
  // caller through SEQUENCE_STEP (every English variant is the EN step).
  function nextPassAfter(idx: number): SectionType | undefined {
    return HANDS_FREE_SEQUENCE.slice(idx + 1).find(passIsPlayable);
  }

  // A pass of the sequence this lesson has and the learner has not turned off.
  // A skipped pass picked by hand still plays (selectTrack does not ask); only
  // the sequence's own moves step over it.
  function passIsPlayable(t: SectionType): boolean {
    if (dialogueRun && !DIALOGUE_RUN_PASSES.includes(t)) return false;
    return !skippedPasses.has(t) && audioSections.some((s) => s.section_type === t);
  }

  function advanceHandsFreePass(idx: number): void {
    const next = nextPassAfter(idx);
    if (next !== undefined) {
      selectTrack(next, null, true);
      startPlay("advance");
      return;
    }
    playing = !audioEl.paused && !audioEl.ended; // forward in the middle of a pass: it sounds on
    if (mediaSession) mediaSession.playbackState = "none";
    updatePositionState();
    handOver();
  }

  // Back to the FIRST pass this lesson has (key_phrases, when it exists), from
  // its beginning — the repeat-lesson loop on `ended`. Found over the
  // sections the lesson actually has, for the same reason as the advance above:
  // selectTrack no-ops on a missing section. Returns false when the lesson has
  // no pass at all, so the caller falls through to the plain end-of-track state.
  function restartHandsFreeSequence(): boolean {
    const first = HANDS_FREE_SEQUENCE.find(passIsPlayable);
    if (first === undefined) return false;
    selectTrack(first, null, true);
    startPlay("repeat");
    return true;
  }

  // --- Public API ---

  return {
    get currentCue() {
      return currentCue;
    },
    get currentSectionIndex() {
      return currentSectionIndex;
    },
    get currentSectionTitle() {
      return currentSectionTitle;
    },
    get playing() {
      return playing;
    },
    get waiting() {
      return waiting;
    },
    get currentTime() {
      return currentTime;
    },
    get duration() {
      return duration;
    },
    get playbackRate() {
      return rate;
    },
    get handsFree() {
      return handsFree;
    },
    get repeatLesson() {
      return repeatLesson;
    },
    get repeatLatched() {
      return repeatLatched;
    },
    get repeatDepth() {
      return repeatDepth;
    },
    get activeSectionType() {
      return activeSectionType;
    },
    get activeCues() {
      return activeCues;
    },
    get hasNextSection() {
      return hasNextSection;
    },
    get resumeSection() {
      return pendingResume !== null ? pendingResumeSection : null;
    },

    play() {
      trace("call:play");
      // The hand-off between lessons calls this without a user gesture directly
      // behind it — see startPlay for what a refusal does.
      playOrReload("call");
    },
    pause() {
      trace("call:pause");
      callOff("pause");
      audioEl.pause();
    },
    togglePlay() {
      trace("call:togglePlay");
      // Branch on the element's real state, not the `playing` flag: if the two
      // ever desync (e.g. a swallowed pause event during a track swap), acting
      // on `playing` could call pause() on an already-paused element — no event
      // fires, so the button stays stuck. Ground truth always recovers.
      // While a recording loads, the button is the truth instead: the element
      // may be paused and still about to play.
      if (waiting) callOff("toggle");
      else if (audioEl.error) reload();
      else if (swapping && playing) {
        callOff("toggle");
        audioEl.pause();
      } else if (audioEl.paused) {
        startPlay("toggle");
      } else {
        audioEl.pause();
      }
    },
    seekBy(delta: number) {
      doSeek(audioEl.currentTime + delta);
    },
    seekTo(time: number) {
      userSeekTo(time);
    },
    seekToCue(cue: Cue) {
      userSeekTo(cue.start_ms / 1000);
    },
    nextSection,
    prevSection,
    restartSection,
    nextSectionAction,
    nextCue: nextCueAction,
    prevCue: prevCueAction,
    repeatCue,
    toggleRepeatLatch,
    selectTrack,
    findPlayableCue,
    playRef,
    playCue,
    setRate(newRate: number) {
      audioEl.playbackRate = newRate;
      rate = newRate;
      updatePositionState();
    },
    setEnunciationRate(newRate: number) {
      enunciationRate = newRate;
      applyEnunciationRate();
    },
    // Changes only what happens when a track ENDS — never the track, the
    // position or play/pause: "where you are is where you are" (the user's
    // call, 2026-09-29). Turning it off used to jump back to the track that was
    // active when it was turned on.
    setHandsFree(v: boolean) {
      if (v !== handsFree) {
        // The transition needs its OWN event. Every trace line already carries
        // `hf=`, but that context field is stale right after a mount: on the
        // real 2026-09-12 car log hands-free was on throughout, and every
        // mediasession-ready line plus the first call:togglePlay still read
        // hf=0. Without this, no reader can tell when the mode actually
        // changed — only what it had settled to by the next event.
        //
        // Inside the `v !== handsFree` guard on purpose: a write that changes
        // nothing must not manufacture a transition.
        trace(v ? "handsfree:on" : "handsfree:off");
      }
      handsFree = v;
    },
    setRepeatLesson(v: boolean) {
      repeatLesson = v;
    },
    setDialogueRun(v: boolean) {
      dialogueRun = v;
    },
    restartSequence(play = true) {
      const first = HANDS_FREE_SEQUENCE.find(passIsPlayable);
      if (first === undefined) return;
      // A dialogue heard last round saved its place at the end of a pass:
      // applied here, it would end the dialogue as it starts.
      pendingResume = null;
      selectTrack(first, null, true);
      if (play) startPlay("restart");
    },
    setRoleTrack(role: string | null, englishCue: boolean, names = false) {
      roleTrack = { role, englishCue, names };
    },
    setSkippedPasses(passes: readonly SectionType[]) {
      skippedPasses = new Set(
        passes.filter((p) => (SKIPPABLE_PASSES as readonly SectionType[]).includes(p)),
      );
    },
    destroy() {
      destroyed = true;
      // Drops every audioEl listener. Without this a torn-down controller kept
      // tracing play/pause/ended/timeupdate and kept writing its own stale
      // section title into the GLOBAL mediaSession metadata.
      listenerAbort.abort();
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("pagehide", onPageHide);
      audioEl.pause();
      if (handOffPending && ownKeepAlive) {
        parkKeepAlive(ownKeepAlive);
        trace("ka:parked");
      } else {
        ownKeepAlive?.destroy();
      }
      saveResume();
      audioEl.src = "";
      // Ownership-scoped: a stale controller must not clear a session another
      // controller now owns (mediaSessionOwner.ts).
      if (mediaSession && releaseMediaSession(ownerToken)) {
        // The same unsupported-action throw applies at teardown, and nulling a
        // handler that was never registered throws too. Each is wrapped
        // silently — the controller is being destroyed, there is no one left to
        // read a trace line.
        const clearHandler = (name: MediaSessionAction) => {
          try {
            mediaSession.setActionHandler(name, null);
          } catch {
            /* teardown continues past an unsupported action */
          }
        };
        clearHandler("play");
        clearHandler("pause");
        clearHandler("seekbackward");
        clearHandler("seekforward");
        clearHandler("previoustrack");
        clearHandler("nexttrack");
        clearHandler("seekto");
        mediaSession.metadata = null;
      }
    },
  };
}
