import { describe, expect, it } from "vitest";
import type { Cue } from "#lib/api.js";
import { englishFor } from "#lib/i18n/labelReveal.js";
import {
  captionKind,
  captionText,
  sectionLineParts,
  shownText,
  storyDrills,
} from "../sectionLine.js";

/** The line as Listen reads it: the two parts joined. */
function sectionLine(cues: Cue[] | null, current: Cue | null, title: string): string {
  const parts = sectionLineParts(cues, current, title);
  if (parts === null) return "";
  return parts.label ? `${parts.head} · ${parts.label}` : parts.head;
}

// Cue shapes copied from the live manifests (2026-11-23): a story drill section
// opens on the narrator's English title, then each drill on one narrator
// instruction; its prompts are in the lesson's language. A rule-built affix
// drill's prompts are the narrator's English.
let nextIndex = 0;
function cue(
  section_index: number,
  phrase_index: number,
  role: string,
  language_code: string,
  text: string,
  section_type = "affix_drill",
): Cue {
  const i = nextIndex++;
  return {
    index: i,
    start_ms: i * 1000,
    end_ms: i * 1000 + 900,
    section_index,
    section_type,
    phrase_index,
    role,
    language_code,
    text,
    ref: role === "narrator" ? { kind: "narration" } : { kind: "drill", target_index: 0 },
  } as Cue;
}

function storyDrill(section = 0): Cue[] {
  return [
    cue(section, 0, "narrator", "en", "Drill"),
    cue(section, 1, "narrator", "en", "Change the sentence."),
    cue(section, 2, "model", "ceb", "Nia siya dinhi."),
    cue(section, 3, "prompt", "ceb", "ako"),
    cue(section, 4, "answer", "ceb", "Nia ko dinhi."),
    cue(section, 5, "narrator", "en", "Answer the question."),
    cue(section, 6, "prompt", "ceb", "Kinsa ang dinhi?"),
    cue(section, 7, "answer", "ceb", "Si Inting."),
  ];
}

// tunatale-h0q3.16: the instruction in Cebuano, its English (once) and the
// grammar hint, as the backend lays them out and the audio route serves them.
const SAID = "Tubaga ang pangutana.";
const ENGLISH = "Answer the question.";
function switchedDrill(): Cue[] {
  return [
    cue(0, 0, "narrator", "en", "Drill"),
    { ...cue(0, 1, "narrator", "ceb", "Gamita ang bag-ong pulong."), english: "Say it with it." },
    cue(0, 2, "instruction_english", "en", "Say it with it."),
    cue(0, 3, "instruction_note", "en", "A short word moves up."),
    cue(0, 4, "model", "ceb", "Nia siya dinhi."),
    cue(0, 5, "prompt", "ceb", "ako"),
    cue(0, 6, "answer", "ceb", "Nia ko dinhi."),
    { ...cue(0, 7, "narrator", "ceb", SAID), english: ENGLISH },
    cue(0, 8, "prompt", "ceb", "Kinsa ang dinhi?"),
    cue(0, 9, "answer", "ceb", "Si Inting."),
  ];
}

describe("instructions in the lesson's language (tunatale-h0q3.16)", () => {
  it("makes the same drills: one per instruction, with its model, hint and steps", () => {
    const cues = switchedDrill();
    const drills = storyDrills(cues)!;
    expect(drills.map((d) => d.opener)).toEqual([cues[1], cues[7]]);
    expect(drills.map((d) => d.model)).toEqual([cues[4], null]);
    expect(drills.map((d) => d.note)).toEqual(["A short word moves up.", ""]);
    expect(drills.map((d) => d.steps.length)).toEqual([1, 1]);
  });

  it("names the drill by the instruction said, from its first line to its last", () => {
    const cues = switchedDrill();
    for (const at of [7, 8, 9])
      expect(sectionLine(cues, cues[at], "Drill")).toBe(`Drill 2 of 2 · ${SAID}`);
    expect(sectionLine(cues, cues[2], "Drill")).toBe("Drill 1 of 2 · Nia siya dinhi.");
  });

  it("keeps the English of a shown instruction for a long-press", () => {
    expect(englishFor("Ikaw si Perla.")).toBeUndefined();
    const perla = { ...cue(0, 1, "narrator", "ceb", "Ikaw si Perla.", "take_role") };
    expect(captionText(perla)).toBe("Ikaw si Perla.");
    expect(englishFor("Ikaw si Perla.")).toBeUndefined(); // rendered before the route knew it
    captionText({ ...perla, english: "Take Perla's part. Say her lines." });
    expect(englishFor("Ikaw si Perla.")).toBe("Take Perla's part. Say her lines.");
  });

  it("captions an instruction's English and a hint as directions on a take-a-role track", () => {
    for (const role of ["narrator", "instruction_english", "instruction_note"])
      expect(captionKind(cue(0, 1, role, "en", "x", "take_role"))).toBe("direction");
  });
});

// tunatale-h0q3.109: a drill that does its first steps for the learner. After the
// model come its English and "Listen." (role opening), the steps said for the
// learner (shown_cue, shown_answer), the note, "Now you.", then the learner's own.
function openingDrills(): Cue[] {
  return [
    cue(0, 0, "narrator", "en", "Drill"),
    cue(0, 1, "narrator", "en", "Say it with the new word."),
    cue(0, 2, "model", "ceb", "Dunay amigo si Huwan."),
    cue(0, 3, "opening", "en", "John has a friend."),
    cue(0, 4, "opening", "en", "Listen."),
    cue(0, 5, "shown_cue", "ceb", "ako"),
    cue(0, 6, "shown_answer", "ceb", "Duna akoy amigo."),
    cue(0, 7, "shown_cue", "ceb", "si Perla"),
    cue(0, 8, "shown_answer", "ceb", "Dunay amigo si Perla."),
    cue(0, 9, "instruction_note", "en", "Words like I and he move up to second place."),
    cue(0, 10, "opening", "en", "Now you."),
    cue(0, 11, "prompt", "ceb", "siya"),
    cue(0, 12, "answer", "ceb", "Duna siyay amigo."),
    cue(0, 13, "narrator", "en", "Make it negative."),
    cue(0, 14, "opening", "en", "Listen."),
    cue(0, 15, "shown_cue", "ceb", "Duna koy kwarta."),
    cue(0, 16, "shown_answer", "ceb", "Wala koy kwarta."),
    cue(0, 17, "opening", "en", "Now you."),
    cue(0, 18, "prompt", "ceb", "Duna kay dyip."),
    cue(0, 19, "answer", "ceb", "Wala kay dyip."),
  ];
}

const pairText = (steps: { prompt: Cue; answer: Cue | null }[]) =>
  steps.map((s) => [s.prompt.text, s.answer?.text ?? null]);

// tunatale-3rhp: "Next" between the shown steps, and the last shown answer said again
// after "Now you." as the sentence the learner's first cue changes.
describe("the sentence a drill starts the learner from (tunatale-3rhp)", () => {
  const cues = [
    cue(0, 0, "narrator", "en", "Drill"),
    cue(0, 1, "narrator", "en", "Say it with the new word."),
    cue(0, 2, "model", "ceb", "Dunay amigo si Huwan."),
    cue(0, 3, "opening", "en", "Listen."),
    cue(0, 4, "shown_cue", "ceb", "ako"),
    cue(0, 5, "shown_answer", "ceb", "Duna akoy amigo."),
    cue(0, 6, "opening", "en", "Next"),
    cue(0, 7, "shown_cue", "ceb", "si Perla"),
    cue(0, 8, "shown_answer", "ceb", "Dunay amigo si Perla."),
    cue(0, 9, "opening", "en", "Now you."),
    cue(0, 10, "start_sentence", "ceb", "Dunay amigo si Perla."),
    cue(0, 11, "prompt", "ceb", "siya"),
    cue(0, 12, "answer", "ceb", "Duna siyay amigo."),
  ];

  it("is its own line, not another example or a step", () => {
    const [drill] = storyDrills(cues)!;
    expect(drill.start).toBe(cues[10]);
    expect(pairText(drill.examples)).toEqual([
      ["ako", "Duna akoy amigo."],
      ["si Perla", "Dunay amigo si Perla."],
    ]);
    expect(pairText(drill.steps)).toEqual([["siya", "Duna siyay amigo."]]);
  });

  it("leaves the line Listen shows on the drill's model", () => {
    expect(sectionLine(cues, cues[10], "Drill")).toBe("Drill 1 of 1 · Dunay amigo si Huwan.");
  });

  it("is null on a drill that says none, as every lesson joined before it (control)", () => {
    expect(storyDrills(openingDrills())!.map((d) => d.start)).toEqual([null, null]);
  });
});

describe("a drill that shows its first steps (tunatale-h0q3.109)", () => {
  it("keeps the steps done for the learner apart from the learner's own", () => {
    const [first, second] = storyDrills(openingDrills())!;
    expect(pairText(first.examples)).toEqual([
      ["ako", "Duna akoy amigo."],
      ["si Perla", "Dunay amigo si Perla."],
    ]);
    expect(pairText(first.steps)).toEqual([["siya", "Duna siyay amigo."]]);
    expect(first.note).toBe("Words like I and he move up to second place.");
    expect(first.model?.text).toBe("Dunay amigo si Huwan.");
    expect(pairText(second.examples)).toEqual([["Duna koy kwarta.", "Wala koy kwarta."]]);
    expect(second.model).toBeNull();
    expect(second.label).toBe("Make it negative.");
  });

  it("still counts one drill per instruction, from its first line to its last", () => {
    const cues = openingDrills();
    expect(storyDrills(cues)).toHaveLength(2);
    expect(sectionLine(cues, cues[10], "Drill")).toBe("Drill 1 of 2 · Dunay amigo si Huwan.");
    expect(sectionLine(cues, cues[14], "Drill")).toBe("Drill 2 of 2 · Make it negative.");
  });

  it("a drill with no shown steps has no examples (control)", () => {
    expect(storyDrills(storyDrill())!.map((d) => d.examples)).toEqual([[], []]);
  });
});

describe("sectionLine", () => {
  it("is empty with no current cue", () => {
    expect(sectionLine(storyDrill(), null, "Drill")).toBe("");
  });

  it("names a non-drill section by its title", () => {
    const cues = [
      cue(1, 0, "narrator", "en", "Natural Speed", "natural_speed"),
      cue(1, 1, "line", "ceb", "Maayong buntag.", "natural_speed"),
    ];
    expect(sectionLine(cues, cues[1], "Natural Speed")).toBe("Natural Speed");
  });

  it("names the section while its title plays, before the first drill", () => {
    const cues = storyDrill();
    expect(sectionLine(cues, cues[0], "Drill")).toBe("Drill");
  });

  it("names a substitution drill by its number and model sentence", () => {
    const cues = storyDrill();
    for (const i of [1, 2, 3, 4]) {
      expect(sectionLine(cues, cues[i], "Drill")).toBe("Drill 1 of 2 · Nia siya dinhi.");
    }
  });

  it("names a drill with no model by its instruction", () => {
    const cues = storyDrill();
    for (const i of [5, 6, 7]) {
      expect(sectionLine(cues, cues[i], "Drill")).toBe("Drill 2 of 2 · Answer the question.");
    }
  });

  it("counts only the current cue's own section in a full manifest", () => {
    const cues = [...storyDrill(0), ...storyDrill(3)];
    const second = cues.slice(8);
    expect(sectionLine(cues, second[6], "Drill")).toBe("Drill 2 of 2 · Answer the question.");
    expect(sectionLine(cues, second[2], "Drill")).toBe("Drill 1 of 2 · Nia siya dinhi.");
  });

  it("leaves a rule-built affix drill as its section title (its prompts are English)", () => {
    const cues = [
      cue(0, 0, "narrator", "en", "Affix Drill"),
      cue(0, 1, "narrator", "en", "Listen and repeat."),
      cue(0, 2, "model", "ceb", "katulog"),
      cue(0, 3, "prompt", "en", "will sleep"),
      cue(0, 4, "answer", "ceb", "matulog"),
    ];
    for (const c of cues) expect(sectionLine(cues, c, "Affix Drill")).toBe("Affix Drill");
  });

  it("falls back to the section title when the controller holds no cues", () => {
    const cues = storyDrill();
    expect(sectionLine(null, cues[3], "Drill")).toBe("Drill");
  });

  it("falls back to the section title when the current cue is not in the list", () => {
    const cues = storyDrill();
    const stray = cue(0, 3, "prompt", "ceb", "ako");
    expect(sectionLine(cues, stray, "Drill")).toBe("Drill");
  });
});

// The model sentence IS the drill's answer pattern, so Listen blurs it with the
// captions (owner, 2026-12-04: "the text gives away the listening drill").
// The parts say which half is that sentence; an instruction gives nothing away.
describe("sectionLineParts", () => {
  it("splits a substitution drill into its count and its model sentence", () => {
    const cues = storyDrill();
    expect(sectionLineParts(cues, cues[3], "Drill")).toEqual({
      head: "Drill 1 of 2",
      label: "Nia siya dinhi.",
      sentence: true,
    });
  });

  it("marks a drill named by its instruction as no sentence", () => {
    const cues = storyDrill();
    expect(sectionLineParts(cues, cues[6], "Drill")).toEqual({
      head: "Drill 2 of 2",
      label: "Answer the question.",
      sentence: false,
    });
  });

  it("is the title alone outside a drill, and null with no cue", () => {
    const cues = storyDrill();
    expect(sectionLineParts(cues, cues[0], "Drill")).toEqual({
      head: "Drill",
      label: "",
      sentence: false,
    });
    expect(sectionLineParts(cues, null, "Drill")).toBeNull();
  });
});

// The boundary rule Listen's line and Read's drill tabs share (tunatale-cs3p slice 3):
// one rule, so a tab can never seek to a drill the line would not name.
describe("storyDrills", () => {
  it("splits a story drill section at each narrator instruction after its title", () => {
    const cues = storyDrill();
    const drills = storyDrills(cues);
    expect(drills).not.toBeNull();
    expect(drills!.map((d) => d.opener)).toEqual([cues[1], cues[5]]);
    expect(drills!.map((d) => d.opener.text)).toEqual([
      "Change the sentence.",
      "Answer the question.",
    ]);
    expect(drills!.map((d) => d.model)).toEqual([cues[2], null]);
    expect(drills!.map((d) => d.label)).toEqual(["Nia siya dinhi.", "Answer the question."]);
  });

  it("pairs each prompt with the answer after it", () => {
    const cues = storyDrill();
    const [first, second] = storyDrills(cues)!;
    expect(first.steps).toEqual([{ prompt: cues[3], answer: cues[4] }]);
    expect(second.steps).toEqual([{ prompt: cues[6], answer: cues[7] }]);
  });

  it("keeps a prompt whose answer was never rendered", () => {
    const cues = storyDrill().slice(0, 4);
    expect(storyDrills(cues)![0].steps).toEqual([{ prompt: cues[3], answer: null }]);
  });

  it("is null for a rule-built affix drill (its prompts are English)", () => {
    const cues = [
      cue(0, 0, "narrator", "en", "Affix Drill"),
      cue(0, 1, "narrator", "en", "Listen and repeat."),
      cue(0, 2, "model", "ceb", "katulog"),
      cue(0, 3, "prompt", "en", "will sleep"),
      cue(0, 4, "answer", "ceb", "matulog"),
    ];
    expect(storyDrills(cues)).toBeNull();
  });

  it("is null for a section that is not a drill, and for no cues", () => {
    expect(storyDrills([cue(1, 0, "line", "ceb", "Maayong buntag.", "natural_speed")])).toBeNull();
    expect(storyDrills([])).toBeNull();
  });
});

describe("the written spelling (tunatale-h0q3.82)", () => {
  it("names the drill by its model's written spelling", () => {
    const cues = storyDrill();
    cues[2].written = "Nîa siyá dínhi.";
    expect(sectionLine(cues, cues[3], "Drill")).toBe("Drill 1 of 2 · Nîa siyá dínhi.");
  });

  it("is the cue's text where the lesson writes none", () => {
    const [c] = storyDrill();
    expect(shownText(c)).toBe("Drill");
    expect(shownText({ ...c, written: "Drîll" })).toBe("Drîll");
    expect(shownText(null)).toBe("");
  });
});

// tunatale-h0q3.104 (owner 12-14, option B): on a take-a-role track the caption
// marks what kind of cue it is. A speaker's name reads "Inting:", your turn too
// (styled apart), and the narrator's Next and scene notes are directions. Every
// spoken line, the English prompt included, stays a plain line.
describe("captionKind / captionText (h0q3.104)", () => {
  const role = (r: string, text: string, lang = "en", type = "take_role") =>
    cue(8, 0, r, lang, text, type);

  it.each([
    ["name", "The woman", "name", "The woman:"],
    ["your_turn", "Inting", "your-turn", "Inting:"],
    ["next", "Next", "direction", "Next"],
    [
      "narrator",
      "Earlier: John and Vincent visit Mr. Abaya.",
      "direction",
      "Earlier: John and Vincent visit Mr. Abaya.",
    ],
  ])("a %s cue (%s) is marked", (r, text, kind, shown) => {
    const c = role(r, text);
    expect(captionKind(c)).toBe(kind);
    expect(captionText(c)).toBe(shown);
  });

  it.each([
    ["context", "ceb", "Maayong buntag."],
    ["answer", "ceb", "Maayo man."],
    ["answer_next", "ceb", "Karon pa gyud."],
    ["prompt", "en", "Is Mr. Abaya there?"],
    ["prompt", "ceb", "Unsa may ato?"],
  ])("a %s line (%s) stays a plain line", (r, lang, text) => {
    const c = role(r, text, lang);
    expect(captionKind(c)).toBeNull();
    expect(captionText(c)).toBe(text);
  });

  it("off a take-a-role track nothing is marked, the narrator included", () => {
    const c = role("narrator", "Key phrases", "en", "key_phrases");
    expect(captionKind(c)).toBeNull();
    expect(captionText(c)).toBe("Key phrases");
  });

  it("a name's written spelling gets the colon; no cue gives an empty caption", () => {
    expect(captionText({ ...role("name", "Doktor"), written: "Doktór" })).toBe("Doktór:");
    expect(captionKind(null)).toBeNull();
    expect(captionText(null)).toBe("");
  });
});
