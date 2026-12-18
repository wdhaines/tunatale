/**
 * The Listen player's Role tab (tunatale-h0q3.88; design
 * .beads-tasks/briefs/design-take-a-role-2026-12.md, rows F1-F5 and F7).
 *
 * A lesson whose story asks for take-a-role has one TAKE_ROLE track per
 * (character, cue form), in rotation order: most lines first. The Role tab
 * plays one of them. Which character is the lesson's study count mod the
 * number of characters, so each study of the lesson plays the next one (owner,
 * 2026-12-06); a tap on the Role chip moves on for this sitting only. The
 * English chip in the tab picks the cue form, starts on Off (the Cebuano cue),
 * and is remembered apart from the dialogue's English chip.
 */
import { describe, it, expect, vi, afterAll, beforeAll, beforeEach } from "vitest";
import { render, fireEvent } from "@testing-library/svelte";
import { tick } from "svelte";

import PillSyncHarness from "../../test/PillSyncHarness.svelte";
import {
  HANDS_FREE_PASSES,
  handsFreePassesPref,
  handsFreePref,
} from "#lib/stores/handsFreePref.svelte.js";
import { takeRoleEnglishPref } from "#lib/stores/takeRoleEnglishPref.svelte.js";
import { takeRoleNamesPref } from "#lib/stores/takeRoleNamesPref.svelte.js";
import { listenedStore as listened } from "#lib/stores/listened.svelte.js";
import { isDrillOnly } from "#lib/lessonKind.js";
import type { Cue, LessonAudio, ReadableLesson } from "#lib/api.js";
import type { PlaybackController } from "#lib/playback/playbackController.svelte.js";
import type { MessageKey } from "#lib/i18n/i18n.svelte.js";
import { registerCatalog, setLocale, setSwitched } from "#lib/i18n/i18n.svelte.js";

const { getListens } = vi.hoisted(() => ({
  getListens: vi.fn(() => Promise.resolve({ lessons: [] as unknown[] })),
}));

vi.mock("#lib/api.js", () => ({
  api: {
    audioUrl: vi.fn((id: string) => `/api/audio/${id}`),
    audioZipUrl: vi.fn((lessonId: string) => `/api/audio/lesson/${lessonId}/zip`),
    getListens,
  },
}));

vi.mock("#lib/sw/prefetch.js", () => ({
  maybePrefetchLesson: vi.fn(() => Promise.resolve()),
}));

vi.mock("#lib/voice/wakeLock.js", () => ({
  createWakeLock: () => ({
    sync: vi.fn(() => Promise.resolve()),
    release: vi.fn(() => Promise.resolve()),
  }),
}));

beforeAll(() => {
  vi.spyOn(HTMLAudioElement.prototype, "play").mockImplementation(function (
    this: HTMLAudioElement,
  ) {
    this.dispatchEvent(new Event("play"));
    return Promise.resolve();
  });
  vi.spyOn(HTMLAudioElement.prototype, "pause").mockImplementation(function (
    this: HTMLAudioElement,
  ) {
    this.dispatchEvent(new Event("pause"));
  });
  Object.defineProperty(HTMLAudioElement.prototype, "currentTime", {
    get() {
      return (this as unknown as Record<string, number>).__tt_currentTime ?? 0;
    },
    set(v: number) {
      (this as unknown as Record<string, number>).__tt_currentTime = v;
      this.dispatchEvent(new Event("timeupdate"));
    },
    configurable: true,
  });
});

// The controller builds its element with `new Audio()`, never in the document;
// recording it at construction is how a test reads what plays and reaches `ended`.
const created: HTMLAudioElement[] = [];
const OrigAudio = globalThis.Audio;
beforeAll(() => {
  globalThis.Audio = class extends OrigAudio {
    constructor(src?: string) {
      super(src);
      created.push(this);
    }
  } as unknown as typeof Audio;
});
afterAll(() => {
  globalThis.Audio = OrigAudio;
});
// The player's own element is the first one a mount creates; the keep-alive
// player (keepAlive.ts) is created later, on the first play.
let base = 0;
const el = () => created[base];
const playing = () => el().src.replace(/^.*\/api\/audio\//, "");
const ended = () => el().dispatchEvent(new Event("ended"));

function cue(
  sectionIndex: number,
  sectionType: string,
  ref: Cue["ref"],
  text = "Maayong buntag.",
): Cue {
  return {
    index: 0,
    start_ms: 0,
    end_ms: 800,
    section_index: sectionIndex,
    section_type: sectionType,
    phrase_index: 0,
    role: "narrator",
    language_code: "ceb",
    text,
    ref,
  };
}

const line = { kind: "line", target_index: 0 } as const;

// Four items three seconds apart, each its own "drill" ref: where a switch lands
// is only visible on a track with more than one item (review R1).
function items(sectionIndex: number, sectionType: string, text: string): Cue[] {
  return [0, 1, 2, 3].map((k) => ({
    ...cue(sectionIndex, sectionType, { kind: "drill", target_index: k }, `${text} ${k}`),
    index: k,
    start_ms: k * 3000,
    end_ms: k * 3000 + 2500,
  }));
}
const DIALOGUE = [
  "key_phrases",
  "natural_speed",
  "slow_speed",
  "translated",
  "slow_translated",
  "en_translated",
  "slow_en_translated",
];
const ROLES = ["Juan", "Maria", "Pedro"];

function lessonAudio({
  roles = true,
  drill = true,
  offset = 0,
  names = false,
  cast = ROLES,
  dialogue = true,
} = {}): LessonAudio {
  const sections: LessonAudio["sections"] = (dialogue ? DIALOGUE : []).map((type, i) => ({
    audio_id: type,
    section_index: i,
    section_type: type,
    title: type,
    cues: [cue(i, type, type === "key_phrases" ? { kind: "key_phrase", target_index: 0 } : line)],
  }));
  if (roles) {
    for (const role of cast) {
      for (const english of [false, true]) {
        // A lesson built with speaker names has a names twin of each track (h0q3.92).
        for (const named of names ? [false, true] : [false]) {
          const i = sections.length;
          sections.push({
            audio_id: `role-${role}-${english ? "en" : "ceb"}${named ? "-names" : ""}`,
            section_index: i,
            section_type: "take_role",
            title: "Take a Role",
            role,
            english_cue: english,
            names: named,
            cues: items(i, "take_role", english ? "Good morning." : "Kumusta?"),
          });
        }
      }
    }
  }
  if (drill) {
    const i = sections.length;
    sections.push({
      audio_id: "affix_drill",
      section_index: i,
      section_type: "affix_drill",
      title: "Drill",
      cues: items(i, "affix_drill", "Milakaw."),
    });
  }
  return {
    audio_id: "a1",
    lesson_id: "l1",
    sections,
    cues: dialogue ? [cue(0, "key_phrases", line)] : sections[0].cues!,
    role_rotation_offset: offset,
  };
}

async function studied(times: number) {
  getListens.mockResolvedValue({
    lessons: times
      ? [{ lesson_id: "l1", listen_count: times, last_listened_at: "2026-12-06" }]
      : [],
  });
  listened.reset();
  await listened.hydrate();
}

function mount(audio = lessonAudio(), onSequenceEnd?: () => void) {
  let ctrl!: PlaybackController;
  base = created.length;
  const r = render(PillSyncHarness, {
    props: {
      audio,
      onSequenceEnd,
      onController: (c: PlaybackController) => {
        ctrl = c;
      },
    },
  });
  const tab = (name: string) =>
    [...r.container.querySelectorAll<HTMLButtonElement>(".phase-btn")].find(
      (b) => b.textContent!.trim() === name,
    );
  const chip = (cls: string) => r.container.querySelector<HTMLButtonElement>(`.${cls}`);
  return {
    ...r,
    tab,
    roleChip: () => chip("role-btn"),
    roleEnglishChip: () => chip("role-english-btn"),
    roleNamesChip: () => chip("role-names-btn"),
    dialogueEnglishChip: () => chip("english-btn"),
    get ctrl() {
      return ctrl;
    },
  };
}

beforeEach(async () => {
  localStorage.clear();
  sessionStorage.clear();
  handsFreePref.init();
  handsFreePassesPref.init();
  takeRoleEnglishPref.init();
  takeRoleNamesPref.init();
  await studied(0);
});

describe("Role tab (h0q3.88)", () => {
  // tunatale-h0q3.104 (owner 12-14, option B): the Role tab's caption marks a
  // speaker's name and your turn with a colon, styled apart from spoken lines,
  // and the narrator's directions as directions; the title keeps the plain text.
  it("h0q3.104: the caption marks names, your turn and directions", async () => {
    const audio = lessonAudio();
    const track = audio.sections!.find((s) => s.audio_id === "role-Juan-ceb")!;
    const rows: [string, string, string][] = [
      ["name", "en", "The woman"],
      ["context", "ceb", "Maayong buntag."],
      ["your_turn", "en", "Juan"],
      ["answer", "ceb", "Maayo man."],
      ["next", "en", "Next"],
      ["narrator", "en", "Earlier: John visits."],
    ];
    track.cues = rows.map(([role, language_code, text], k) => ({
      ...cue(track.section_index, "take_role", { kind: "drill", target_index: k }, text),
      index: k,
      role,
      language_code,
      start_ms: k * 3000,
      end_ms: k * 3000 + 2500,
    }));
    const m = mount(audio);
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    const seen: [string, string, string][] = [];
    for (let k = 0; k < rows.length; k++) {
      el().currentTime = k * 3 + 0.5;
      await tick();
      const caption = m.container.querySelector<HTMLElement>(".current-line")!;
      const kind = [...caption.classList].find((c) => c.startsWith("cue-")) ?? "";
      seen.push([caption.textContent!.trim(), kind, caption.title]);
    }
    expect(seen).toEqual([
      ["The woman:", "cue-name", "The woman"],
      ["Maayong buntag.", "", "Maayong buntag."],
      ["Juan:", "cue-your-turn", "Juan"],
      ["Maayo man.", "", "Maayo man."],
      ["Next", "cue-direction", "Next"],
      ["Earlier: John visits.", "cue-direction", "Earlier: John visits."],
    ]);
  });

  it("F1: is shown only when the lesson has take-a-role tracks", async () => {
    const withRoles = mount();
    await tick();
    expect(withRoles.tab("Role")).toBeDefined();
    withRoles.unmount();

    const without = mount(lessonAudio({ roles: false }));
    await tick();
    expect(without.tab("Role")).toBeUndefined();
    expect(without.tab("Drill")).toBeDefined();
  });

  it.each([
    [0, "Juan"],
    [1, "Maria"],
    [2, "Pedro"],
    [3, "Juan"],
  ])("F2: studied %i times, the tab plays %s", async (times, role) => {
    await studied(times);
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    expect(m.roleChip()!.textContent).toContain(role);
    expect(playing()).toBe(`role-${role}-ceb`);
    expect(m.ctrl.activeSectionType).toBe("take_role");
  });

  it.each([
    [0, "Juan"],
    [2, "Juan"],
    [3, "Maria"],
    [5, "Juan"],
  ])(
    "h0q3.92: with 2 studies from before take-a-role, studied %i times plays %s",
    async (times, role) => {
      // Wolff 1 part 1 had 3 studies before it gained its Role tracks, and the
      // whole count gave its 4th character; the owner's rule is biggest part first.
      // An offset of 2 over three characters: every row differs from count mod 3.
      await studied(times);
      const m = mount(lessonAudio({ offset: 2 }));
      await tick();
      await fireEvent.click(m.tab("Role")!);
      await tick();
      expect(m.roleChip()!.textContent).toContain(role);
      expect(playing()).toBe(`role-${role}-ceb`);
    },
  );

  it("h0q3.101: a described character's chip follows the UI-label switch; a name stays as written", async () => {
    const driver = "speaker.driver" as MessageKey;
    registerCatalog("ceb", { [driver]: "Drayber" });
    setLocale("ceb");
    try {
      const m = mount(lessonAudio({ cast: ["The driver", "Dodong"] }));
      await tick();
      await fireEvent.click(m.tab("Role")!);
      await tick();
      expect(m.roleChip()!.textContent).toContain("The driver");
      setSwitched(new Set([driver]));
      await tick();
      expect(m.roleChip()!.textContent).toContain("Drayber");
      expect(playing()).toBe("role-The%20driver-ceb");
      await fireEvent.click(m.roleChip()!);
      await tick();
      expect(m.roleChip()!.textContent).toContain("Dodong");
    } finally {
      setLocale("en");
      setSwitched(new Set());
    }
  });

  it("F3: a tap moves to the next character; reopening goes back to the rotation", async () => {
    await studied(1);
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    const seen = [m.roleChip()!.textContent];
    const tracks = [playing()];
    for (let i = 0; i < 3; i++) {
      await fireEvent.click(m.roleChip()!);
      await tick();
      seen.push(m.roleChip()!.textContent);
      tracks.push(playing());
    }
    expect(seen.map((s) => ROLES.find((r) => s!.includes(r)))).toEqual([
      "Maria",
      "Pedro",
      "Juan",
      "Maria",
    ]);
    expect(tracks).toEqual(["role-Maria-ceb", "role-Pedro-ceb", "role-Juan-ceb", "role-Maria-ceb"]);
    m.unmount();

    const again = mount();
    await tick();
    await fireEvent.click(again.tab("Role")!);
    await tick();
    expect(again.roleChip()!.textContent).toContain("Maria");
    expect(playing()).toBe("role-Maria-ceb");
  });

  it("N9: the Names chip starts on On and plays the names track; Off plays the plain one, and is remembered", async () => {
    const m = mount(lessonAudio({ names: true }));
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    expect(m.roleNamesChip()!.textContent).toContain("On");
    expect(playing()).toBe("role-Juan-ceb-names");

    await fireEvent.click(m.roleNamesChip()!);
    await tick();
    expect(m.roleNamesChip()!.textContent).toContain("Off");
    expect(playing()).toBe("role-Juan-ceb");
    expect(localStorage.getItem("takeRoleNames")).toBe("off");
    m.unmount();

    takeRoleNamesPref.init();
    const next = mount(lessonAudio({ names: true }));
    await tick();
    await fireEvent.click(next.tab("Role")!);
    await tick();
    expect(next.roleNamesChip()!.textContent).toContain("Off");
    expect(playing()).toBe("role-Juan-ceb");
  });

  it("N9: names and English cues combine; each pair plays its own track", async () => {
    const m = mount(lessonAudio({ names: true }));
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    const seen = [playing()];
    await fireEvent.click(m.roleEnglishChip()!);
    await tick();
    seen.push(playing());
    await fireEvent.click(m.roleNamesChip()!);
    await tick();
    seen.push(playing());
    await fireEvent.click(m.roleEnglishChip()!);
    await tick();
    seen.push(playing());
    expect(seen).toEqual([
      "role-Juan-ceb-names",
      "role-Juan-en-names",
      "role-Juan-en",
      "role-Juan-ceb",
    ]);
  });

  it("N9: a lesson rendered before names has no Names chip and plays its plain track", async () => {
    const m = mount(lessonAudio());
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    expect(m.roleNamesChip()).toBeNull();
    expect(playing()).toBe("role-Juan-ceb");
  });

  it("F4: the English chip starts on Off, plays the English-cue track, and is its own preference", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    expect(m.roleEnglishChip()!.textContent).toContain("Off");
    expect(m.dialogueEnglishChip()).toBeNull();

    await fireEvent.click(m.roleEnglishChip()!);
    await tick();
    expect(m.roleEnglishChip()!.textContent).toContain("Before");
    expect(playing()).toBe("role-Juan-en");
    expect(localStorage.getItem("takeRoleEnglish")).toBe("before");
    // The dialogue's English is untouched by it.
    const stored = JSON.parse(localStorage.getItem("lessonPlayerSelection") ?? "{}");
    expect(stored.english ?? "off").toBe("off");

    await fireEvent.click(m.tab("Dialogue")!);
    await tick();
    expect(m.dialogueEnglishChip()!.textContent).toContain("Off");
    m.unmount();

    // Remembered: the next lesson opens its Role tab on English cues.
    takeRoleEnglishPref.init();
    const next = mount();
    await tick();
    await fireEvent.click(next.tab("Role")!);
    await tick();
    expect(next.roleEnglishChip()!.textContent).toContain("Before");
    expect(playing()).toBe("role-Juan-en");
    await fireEvent.click(next.roleEnglishChip()!);
    await tick();
    expect(playing()).toBe("role-Juan-ceb");
    expect(localStorage.getItem("takeRoleEnglish")).toBe("off");
  });

  it("the Role tab is never remembered as where a lesson opens", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await tick();
    const stored = JSON.parse(localStorage.getItem("lessonPlayerSelection") ?? "{}");
    expect(stored.phase ?? "dialogue").toBe("dialogue");
  });

  it("F5: hands-free plays take-a-role after English and before the drill, in the default role and cue form", async () => {
    await studied(2);
    takeRoleEnglishPref.set("before");
    const m = mount();
    await tick();
    m.ctrl.setHandsFree(true);
    m.ctrl.selectTrack("translated", null, true);
    await tick();
    ended();
    await tick();
    expect(m.ctrl.activeSectionType).toBe("take_role");
    expect(playing()).toBe("role-Pedro-en");
    ended();
    await tick();
    expect(m.ctrl.activeSectionType).toBe("affix_drill");
  });

  it("F5: the pass can be turned off like the others", async () => {
    expect(handsFreePassesPref.forLesson(HANDS_FREE_PASSES).setOn("role", false)).toBe(true);
    const m = mount();
    await tick();
    m.ctrl.setHandsFree(true);
    m.ctrl.selectTrack("translated", null, true);
    await tick();
    ended();
    await tick();
    expect(m.ctrl.activeSectionType).toBe("affix_drill");
  });

  it("R2: a lesson without take-a-role offers no Take a Role pass, and keeps one dialogue pass on", async () => {
    localStorage.setItem("handsFreePassesOff", "natural,english");
    handsFreePassesPref.init();
    const m = mount(lessonAudio({ roles: false }));
    await tick();
    await fireEvent.contextMenu(m.container.querySelector(".hands-free-toggle")!);
    await tick();
    const rows = [...m.container.querySelectorAll<HTMLLabelElement>(".hands-free-passes label")];
    expect(rows.map((l) => l.textContent!.trim())).toEqual(["Natural", "Enunciated", "English"]);
    expect(rows[1].querySelector("input")!.disabled).toBe(true);
  });

  it("the passes popover lists take-a-role", async () => {
    const m = mount();
    await tick();
    await fireEvent.contextMenu(m.container.querySelector(".hands-free-toggle")!);
    await tick();
    const labels = [...m.container.querySelectorAll(".hands-free-passes label")].map((l) =>
      l.textContent!.trim(),
    );
    expect(labels).toContain("Take a Role");
  });

  it("an external switch onto a take-a-role track lights the Role tab", async () => {
    const m = mount();
    await tick();
    m.ctrl.selectTrack("take_role");
    await tick();
    expect(m.tab("Role")!.classList.contains("active")).toBe(true);
  });
});

// Take a Role as its own lesson (tunatale-h0q3.110, design rows R5-R7): the learner's
// turns alone, at the end of a part's block.
describe("a Take a Role lesson (h0q3.110)", () => {
  const roleLesson = () => lessonAudio({ dialogue: false, drill: false });

  it("R5: draws no phase row and opens on the role track, with its Role and English chips", async () => {
    const m = mount(roleLesson());
    await tick();
    expect(m.container.querySelector(".phase-row")).toBeNull();
    expect(m.ctrl.activeSectionType).toBe("take_role");
    expect(playing()).toBe("role-Juan-ceb");
    expect(m.roleChip()).not.toBeNull();
    expect(m.roleEnglishChip()).not.toBeNull();
  });

  it("R5: the Role and English chips switch its track", async () => {
    const m = mount(roleLesson());
    await tick();
    await fireEvent.click(m.roleChip()!);
    await tick();
    expect(playing()).toBe("role-Maria-ceb");
    await fireEvent.click(m.roleEnglishChip()!);
    await tick();
    expect(playing()).toBe("role-Maria-en");
  });

  it("R5: a remembered Key phrases selection still opens it on its role track", async () => {
    localStorage.setItem(
      "lessonPlayerSelection",
      JSON.stringify({ phase: "key_phrases", enunciation: "natural", english: "off" }),
    );
    const m = mount(roleLesson());
    await tick();
    expect(m.ctrl.activeSectionType).toBe("take_role");
    expect(m.roleChip()).not.toBeNull();
  });

  it("R7: studied once it plays the second character, twice the third", async () => {
    await studied(1);
    const first = mount(roleLesson());
    await tick();
    expect(playing()).toBe("role-Maria-ceb");
    first.unmount();
    await studied(2);
    mount(roleLesson());
    await tick();
    expect(playing()).toBe("role-Pedro-ceb");
  });

  it("R5/R6: hands-free plays its role track and then hands on, with the Take a Role pass switched off", async () => {
    localStorage.setItem("handsFreePassesOff", "role");
    handsFreePassesPref.init();
    handsFreePref.set("on");
    handsFreePref.armHandoff();
    const onSequenceEnd = vi.fn();
    const m = mount(roleLesson(), onSequenceEnd);
    await tick();
    expect(m.ctrl.activeSectionType).toBe("take_role");
    expect(playing()).toBe("role-Juan-ceb");
    expect(m.roleChip()).not.toBeNull();
    ended();
    await tick();
    expect(onSequenceEnd).toHaveBeenCalledTimes(1);
  });

  it("R6 control: on a dialogue lesson the switched-off pass is stepped over", async () => {
    localStorage.setItem("handsFreePassesOff", "role");
    handsFreePassesPref.init();
    const m = mount();
    await tick();
    m.ctrl.setHandsFree(true);
    m.ctrl.selectTrack("translated", null, true);
    await tick();
    ended();
    await tick();
    expect(m.ctrl.activeSectionType).toBe("affix_drill");
  });
});

describe("F7: lesson kind", () => {
  it("a dialogue lesson with take-a-role sections is not a drill lesson", () => {
    const lesson = {
      sections: [{ type: "natural_speed" }, { type: "take_role" }, { type: "affix_drill" }],
    } as unknown as ReadableLesson;
    expect(isDrillOnly(lesson)).toBe(false);
  });
});

// --- The review of PR #520 (findings-review-2026-12-07.md) --------------------

/** Play from *seconds* into the track that is loaded, then let a swap's seek land. */
async function at(seconds: number) {
  el().dispatchEvent(new Event("loadedmetadata"));
  el().currentTime = seconds;
  await tick();
}
async function landed() {
  el().dispatchEvent(new Event("loadedmetadata"));
  await tick();
  return el().currentTime;
}

describe("R1: a chip tap or a tab switch starts the new track at its beginning", () => {
  it("the Role chip, mid-track, starts the next character's part from the start", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await at(6.5); // Juan's item 2
    await fireEvent.click(m.roleChip()!);
    expect(playing()).toBe("role-Maria-ceb");
    expect(await landed()).toBe(0);
  });

  it("the English chip, mid-track, starts the English-cue track from the start", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await at(9.5);
    await fireEvent.click(m.roleEnglishChip()!);
    expect(playing()).toBe("role-Juan-en");
    expect(await landed()).toBe(0);
  });

  it("Role to Drill and Drill to Role start at the beginning", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await at(9.5);
    await fireEvent.click(m.tab("Drill")!);
    expect(playing()).toBe("affix_drill");
    expect(await landed()).toBe(0);
    await at(9.5);
    await fireEvent.click(m.tab("Role")!);
    expect(playing()).toBe("role-Juan-ceb");
    expect(await landed()).toBe(0);
  });

  it("control: reselecting the same recording keeps the place", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await at(6.5);
    m.ctrl.selectTrack("take_role");
    expect(await landed()).toBe(6);
  });
});

describe("R3: a study count that arrives after mount", () => {
  it("moves the track with the chip", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    expect(playing()).toBe("role-Juan-ceb");
    await studied(1);
    await tick();
    expect(m.roleChip()!.textContent).toContain("Maria");
    expect(playing()).toBe("role-Maria-ceb");
  });

  it("leaves a character the learner tapped to alone", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    await fireEvent.click(m.roleChip()!); // Maria, by hand
    await studied(2);
    await tick();
    expect(m.roleChip()!.textContent).toContain("Maria");
    expect(playing()).toBe("role-Maria-ceb");
  });

  it("off the Role tab, changes nothing that plays", async () => {
    mount();
    await tick();
    const before = playing();
    await studied(1);
    await tick();
    expect(playing()).toBe(before);
  });
});

describe("R4: Read never plays a take-a-role track", () => {
  it("switching to Read from the Role tab plays the dialogue", async () => {
    const m = mount();
    await tick();
    await fireEvent.click(m.tab("Role")!);
    expect(m.ctrl.activeSectionType).toBe("take_role");
    await m.rerender({ compact: true });
    await tick();
    expect(m.ctrl.activeSectionType).toBe("natural_speed");
  });
});
