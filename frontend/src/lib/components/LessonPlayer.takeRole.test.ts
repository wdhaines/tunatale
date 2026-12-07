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
import { handsFreePassesPref, handsFreePref } from "#lib/stores/handsFreePref.svelte.js";
import { takeRoleEnglishPref } from "#lib/stores/takeRoleEnglishPref.svelte.js";
import { listenedStore as listened } from "#lib/stores/listened.svelte.js";
import { isDrillOnly } from "#lib/lessonKind.js";
import type { Cue, LessonAudio, ReadableLesson } from "#lib/api.js";
import type { PlaybackController } from "#lib/playback/playbackController.svelte.js";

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

function lessonAudio({ roles = true, drill = true } = {}): LessonAudio {
  const sections: LessonAudio["sections"] = DIALOGUE.map((type, i) => ({
    audio_id: type,
    section_index: i,
    section_type: type,
    title: type,
    cues: [cue(i, type, type === "key_phrases" ? { kind: "key_phrase", target_index: 0 } : line)],
  }));
  if (roles) {
    for (const role of ROLES) {
      for (const english of [false, true]) {
        const i = sections.length;
        sections.push({
          audio_id: `role-${role}-${english ? "en" : "ceb"}`,
          section_index: i,
          section_type: "take_role",
          title: "Take a Role",
          role,
          english_cue: english,
          cues: [
            cue(
              i,
              "take_role",
              { kind: "drill", target_index: 0 },
              english ? "Good morning." : "Kumusta?",
            ),
          ],
        });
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
      cues: [cue(i, "affix_drill", { kind: "drill", target_index: 0 })],
    });
  }
  return { audio_id: "a1", lesson_id: "l1", sections, cues: [cue(0, "key_phrases", line)] };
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

function mount(audio = lessonAudio()) {
  let ctrl!: PlaybackController;
  base = created.length;
  const r = render(PillSyncHarness, {
    props: {
      audio,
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
  await studied(0);
});

describe("Role tab (h0q3.88)", () => {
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
    expect(handsFreePassesPref.setOn("role", false)).toBe(true);
    const m = mount();
    await tick();
    m.ctrl.setHandsFree(true);
    m.ctrl.selectTrack("translated", null, true);
    await tick();
    ended();
    await tick();
    expect(m.ctrl.activeSectionType).toBe("affix_drill");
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

describe("F7: lesson kind", () => {
  it("a dialogue lesson with take-a-role sections is not a drill lesson", () => {
    const lesson = {
      sections: [{ type: "natural_speed" }, { type: "take_role" }, { type: "affix_drill" }],
    } as unknown as ReadableLesson;
    expect(isDrillOnly(lesson)).toBe(false);
  });
});
