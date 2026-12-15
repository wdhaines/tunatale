import { describe, expect, it } from "vitest";
import type { GradePlanCard, TranscriptData } from "#lib/api.js";
import {
  NO_EXERCISE,
  makeChoiceDrill,
  makeGradePlanCard,
  makeQuestionDrill,
  makeWordToken,
} from "../../test/factories";
import {
  daysUntil,
  DEFAULT_RANGE,
  dueLabel,
  dueTag,
  gradeHref,
  safeBack,
  englishIsTheCue,
  drillFront,
  gradeKey,
  parseRange,
  sayLine,
  oneRowPerSentence,
  serializeRange,
  stepRange,
} from "./grade";

describe("stepRange", () => {
  it("moves one day at a time inside 0..30", () => {
    expect(stepRange(3, 1)).toBe(4);
    expect(stepRange(3, -1)).toBe(2);
    expect(stepRange(0, -1)).toBe(0);
    expect(stepRange(30, 1)).toBe(30);
  });

  it("steps down from all to two weeks, and stays at all going up", () => {
    expect(stepRange(null, -1)).toBe(14);
    expect(stepRange(null, 1)).toBeNull();
  });
});

describe("parseRange / serializeRange", () => {
  it("round-trips a day count and all", () => {
    for (const r of [0, 3, 7, 21, null]) expect(parseRange(serializeRange(r))).toBe(r);
    expect(serializeRange(null)).toBe("all");
    expect(serializeRange(5)).toBe("5");
  });

  it("falls back to three days on nothing stored or garbage, and caps a large count", () => {
    expect(DEFAULT_RANGE).toBe(3);
    expect(parseRange(null)).toBe(3);
    expect(parseRange("")).toBe(3);
    expect(parseRange("-2")).toBe(3);
    expect(parseRange("soon")).toBe(3);
    expect(parseRange("999")).toBe(30);
  });
});

describe("daysUntil / dueLabel", () => {
  const now = new Date(2026, 10, 14, 21, 30); // local 14 Nov, evening

  it("counts calendar days in the viewer's zone, reading a bare ISO time as UTC", () => {
    const at = (d: Date) => d.toISOString().replace("Z", "");
    expect(daysUntil(at(new Date(2026, 10, 14, 6, 0)), now)).toBe(0);
    expect(daysUntil(at(new Date(2026, 10, 16, 23, 0)), now)).toBe(2);
    expect(daysUntil(at(new Date(2026, 10, 12, 1, 0)), now)).toBe(-2);
    expect(daysUntil(new Date(2026, 10, 15, 8, 0).toISOString(), now)).toBe(1);
  });

  it("reads an explicit offset as given", () => {
    const due = new Date(2026, 10, 17, 12, 0);
    const offset = due.toISOString().replace("Z", "+00:00");
    expect(daysUntil(offset, now)).toBe(3);
  });

  it("labels late, today and ahead", () => {
    expect(dueLabel(-2)).toBe("2d late");
    expect(dueLabel(0)).toBe("today");
    expect(dueLabel(4)).toBe("in 4d");
  });
});

describe("dueTag", () => {
  const now = new Date(2026, 10, 14, 1, 30); // 01:30 local: after midnight, before Anki's 04:00 rollover

  it("takes 'today' from the server's grade_class, not the viewer's calendar (Fable F3)", () => {
    // The server classed it due (inside its Anki day), so it reads today whatever
    // the viewer's calendar says about its due time.
    const due = makeGradePlanCard({
      grade_class: "due",
      due_at: new Date(2026, 10, 14, 23, 0).toISOString(),
    });
    expect(dueTag(due, now)).toEqual({ label: "today", over: true });
    const learning = makeGradePlanCard({
      grade_class: "learning",
      due_at: new Date(2026, 10, 14, 1, 0).toISOString(),
    });
    expect(dueTag(learning, now)).toEqual({ label: "today", over: true });
  });

  it("an ahead row never reads today, even when its calendar day is today", () => {
    // Due at 03:00 today: before the 04:00 rollover it belongs to the next Anki day.
    const ahead = makeGradePlanCard({
      grade_class: "ahead",
      due_at: new Date(2026, 10, 14, 3, 0).toISOString(),
    });
    expect(dueTag(ahead, now)).toEqual({ label: "in 1d", over: false });
    const later = makeGradePlanCard({
      grade_class: "ahead",
      due_at: new Date(2026, 10, 17, 9, 0).toISOString(),
    });
    expect(dueTag(later, now)).toEqual({ label: "in 3d", over: false });
  });

  it("a due row from an earlier day says how late it is", () => {
    const late = makeGradePlanCard({
      grade_class: "due",
      due_at: new Date(2026, 10, 12, 9, 0).toISOString(),
    });
    expect(dueTag(late, now)).toEqual({ label: "2d late", over: true });
  });
});

describe("gradeKey", () => {
  it("keys a row by card and direction", () => {
    expect(gradeKey({ item_id: 9, direction: "production" })).toBe("9:production");
  });
});

describe("sayLine", () => {
  const transcript: TranscriptData = {
    lesson_id: "l1",
    key_phrases: [],
    dialogue_lines: [
      { role: "female-1", words: [makeWordToken({ surface: "Maayong", srs_item_id: 3 })] },
      {
        role: "male-1",
        words: [
          makeWordToken({ surface: "Nia", srs_item_id: 4 }),
          makeWordToken({ surface: "mi", srs_item_id: 5, collocation_span_id: 20 }),
          makeWordToken({
            surface: "dinhi",
            srs_item_id: 6,
            collocation_span_id: 20,
            suffix_punct: ".",
          }),
          makeWordToken({ surface: "Oo", prefix_punct: "¡", srs_item_id: 7 }),
        ],
      },
    ],
  };

  it("hides a word card in place in the first line that carries it", () => {
    const line = sayLine(makeGradePlanCard({ item_id: 4, gloss: "is here" }), transcript);
    expect(line).toEqual({
      role: "male-1",
      before: "",
      hidden: "Nia",
      after: " mi dinhi. ¡Oo",
      english: "is here",
      prompt: [],
      promptEnglish: [],
      choice: null,
    });
  });

  it("hides only the first occurrence of a word that appears twice in its line (Fable F2)", () => {
    const twice: TranscriptData = {
      lesson_id: "l1",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "male-1",
          words: ["Nia", "mi", "dinhi", "kay", "nia", "si", "Gamelo"].map((surface, i) =>
            makeWordToken({ surface, srs_item_id: surface.toLowerCase() === "nia" ? 4 : 50 + i }),
          ),
        },
      ],
    };
    const line = sayLine(makeGradePlanCard({ item_id: 4 }), twice);
    expect([line.before, line.hidden, line.after]).toEqual([
      "",
      "Nia",
      " mi dinhi kay nia si Gamelo",
    ]);
  });

  describe("draws the line in the spelling its sentence card shows (tunatale-sdhu)", () => {
    const plain = "Nia mi dinhi. ¡Oo";
    const marked = "Nîa mi dínhi. ¡Óo";

    it("hides the card's spelling of the word in the card's spelling of the line", () => {
      const line = sayLine(makeGradePlanCard({ item_id: 4 }), transcript, { [plain]: marked });
      expect([line.before, line.hidden, line.after]).toEqual(["", "Nîa", " mi dínhi. ¡Óo"]);
    });

    it("keys the line by its sentence when the transcript sends one", () => {
      const sent: TranscriptData = {
        ...transcript,
        dialogue_lines: transcript.dialogue_lines.map((l) => ({ ...l, sentence: `${l.role}!` })),
      };
      const line = sayLine(makeGradePlanCard({ item_id: 20, kind: "phrase" }), sent, {
        "male-1!": marked,
      });
      expect([line.before, line.hidden, line.after]).toEqual(["Nîa ", "mi dínhi.", " ¡Óo"]);
    });

    it("keeps the lesson's spelling when the line has no card's, or its words do not line up", () => {
      const none: Record<string, string>[] = [{}, { [plain]: "Nîa mi dínhi." }];
      for (const spellings of none) {
        const line = sayLine(makeGradePlanCard({ item_id: 4 }), transcript, spellings);
        expect([line.before, line.hidden, line.after]).toEqual(["", "Nia", " mi dinhi. ¡Oo"]);
      }
    });
  });

  it("hides a phrase card's whole span", () => {
    const line = sayLine(makeGradePlanCard({ item_id: 20, kind: "phrase" }), transcript);
    expect([line.before, line.hidden, line.after]).toEqual(["Nia ", "mi dinhi.", " ¡Oo"]);
  });

  it("falls back to the card's own text when no line carries it, or there is no transcript", () => {
    const card = makeGradePlanCard({ item_id: 99, text: "bir", gloss: "beer" });
    for (const t of [transcript, null]) {
      expect(sayLine(card, t)).toEqual({
        role: null,
        before: "",
        hidden: "bir",
        after: "",
        english: "beer",
        prompt: [],
        promptEnglish: [],
        choice: null,
      });
    }
  });

  it("splits a sentence card around its blank, and hides the whole line when it has none", () => {
    const blank = makeGradePlanCard({
      kind: "sentence",
      text: "Nia mi dinhi.",
      gloss: "We are here.",
      blank_start: 4,
      blank_end: 6,
    });
    expect([
      sayLine(blank, null).before,
      sayLine(blank, null).hidden,
      sayLine(blank, null).after,
    ]).toEqual(["Nia ", "mi", " dinhi."]);
    const whole = makeGradePlanCard({ kind: "sentence", text: "Nia man." });
    expect([
      sayLine(whole, null).before,
      sayLine(whole, null).hidden,
      sayLine(whole, null).after,
    ]).toEqual(["", "Nia man.", ""]);
  });

  it("puts a sentence card's cue, the line before with its speaker, above the line", () => {
    // Owner, 2026-11-21: a whole line hidden needs a cue, the one its Anki front shows.
    const cued = makeGradePlanCard({
      kind: "sentence",
      text: "Nia man.",
      cue: { speaker: "Kari", text: "Hei!" },
    });
    expect(sayLine(cued, null).prompt).toEqual(["Kari: Hei!"]);
    expect(sayLine(makeGradePlanCard({ kind: "sentence", text: "Nia man." }), null).prompt).toEqual(
      [],
    );
  });

  it("shows a narrator's cue with no speaker label (tunatale-h0q3.75)", () => {
    // Owner, 2026-12-14: a narrator line shows no label, so no stray colon either.
    const narrated = makeGradePlanCard({
      kind: "sentence",
      text: "Nia man.",
      cue: { speaker: "", text: "Búntag na." },
    });
    expect(sayLine(narrated, null).prompt).toEqual(["Búntag na."]);
  });

  it("the English is the cue only when nothing else of the line is shown", () => {
    const whole = makeGradePlanCard({ kind: "sentence", text: "Nia man." });
    expect(englishIsTheCue(sayLine(whole, null))).toBe(true);
    const cued = makeGradePlanCard({
      kind: "sentence",
      text: "Nia man.",
      cue: { speaker: "Kari", text: "Hei!" },
    });
    expect(englishIsTheCue(sayLine(cued, null))).toBe(false);
    const blank = makeGradePlanCard({
      kind: "sentence",
      text: "Nia mi.",
      blank_start: 4,
      blank_end: 6,
    });
    expect(englishIsTheCue(sayLine(blank, null))).toBe(false);
    const tail = makeGradePlanCard({
      kind: "sentence",
      text: "Nia mi.",
      blank_start: 0,
      blank_end: 3,
    });
    expect(englishIsTheCue(sayLine(tail, null))).toBe(false);
  });

  it("puts a drill's worked example and new cue above its hidden answer", () => {
    const drill = {
      kind: "transformation" as const,
      step: 2,
      of: 5,
      cue: "Moadto ko.",
      answer: "Miadto ko.",
      english: "I went.",
      before: "Mikaon ko.",
      before_cue: "Mokaon ko.",
      answer_audio_url: null,
      before_audio_url: null,
      before_cue_audio_url: null,
      ...NO_EXERCISE,
      cue_audio_url: null,
    };
    const line = sayLine(
      makeGradePlanCard({ kind: "drill", direction: "production", drill }),
      null,
    );
    // Framed as the Review card frames it (owner, 2026-11-21: a bare cue has no instruction):
    // the worked pair, then the new cue to transform.
    expect(line.prompt).toEqual(["Mokaon ko. → Mikaon ko.", "Moadto ko. → ?"]);
    expect(line.hidden).toBe("Miadto ko.");
    expect(line.english).toBe("I went.");

    const sub = sayLine(
      makeGradePlanCard({
        kind: "drill",
        drill: { ...drill, kind: "substitution", before_cue: null },
      }),
      null,
    );
    expect(sub.prompt).toEqual(["Mikaon ko.", "+ Moadto ko."]);

    // No sentence before: the cue stands alone (a question to answer).
    const qa = sayLine(
      makeGradePlanCard({
        kind: "drill",
        drill: {
          ...drill,
          kind: "question_answer",
          before: null,
          before_cue: null,
          cue: "Asa ka?",
        },
      }),
      null,
    );
    expect(qa.prompt).toEqual(["Asa ka?"]);
  });

  it("carries a drill's prompt English as rows in the front's order, none where none is authored", () => {
    // tunatale-h0q3.79 (owner, 2026-12-06): the sentence before and the cue's gloss, as the note's back.
    const base = {
      step: 1,
      of: 6,
      answer: "Migawas ko ganiha.",
      english: "I went out earlier today.",
      answer_audio_url: null,
      before_audio_url: null,
      before_cue_audio_url: null,
      ...NO_EXERCISE,
      cue_audio_url: null,
    };
    const sub = sayLine(
      makeGradePlanCard({
        kind: "drill",
        drill: {
          ...base,
          kind: "substitution",
          cue: "ganiha",
          before: "Mogawas ko unya.",
          before_cue: null,
          before_english: "I'll go out later.",
          cue_english: "earlier today",
        },
      }),
      null,
    );
    expect(sub.promptEnglish).toEqual([
      { text: "Mogawas ko unya.", english: "I'll go out later." },
      { text: "+ ganiha", english: "earlier today" },
    ]);

    const pair = sayLine(
      makeGradePlanCard({
        kind: "drill",
        drill: {
          ...base,
          kind: "transformation",
          cue: "Hun er her.",
          before: "Hvor er han?",
          before_cue: "Han er der.",
          before_english: "Where is he?",
          before_cue_english: "He is there.",
          cue_english: "She is here.",
        },
      }),
      null,
    );
    expect(pair.promptEnglish).toEqual([
      { text: "Han er der.", english: "He is there." },
      { text: "Hvor er han?", english: "Where is he?" },
      { text: "Hun er her.", english: "She is here." },
    ]);

    const none = sayLine(
      makeGradePlanCard({
        kind: "drill",
        drill: { ...base, kind: "substitution", cue: "x", before: "y", before_cue: null },
      }),
      null,
    );
    expect(none.promptEnglish).toEqual([]);
    expect(sayLine(makeGradePlanCard({ text: "dínhi" }), null).promptEnglish).toEqual([]);
    expect(
      sayLine(makeGradePlanCard({ kind: "drill", drill: makeChoiceDrill() }), null).promptEnglish,
    ).toEqual([]);
  });

  it("a choice step carries its choices, its parts and its picture; the answer stays the hidden part", () => {
    // tunatale-h0q3.83: a fill-in has no cue, so nothing is prompted above its sentence.
    const line = sayLine(
      makeGradePlanCard({ kind: "drill", direction: "production", drill: makeChoiceDrill() }),
      null,
    );
    expect(line.prompt).toEqual([]);
    expect(line.hidden).toBe("Hun er her i dag.");
    expect(line.english).toBe("She is here today.");
    expect(line.choice).toEqual({
      choices: ["han", "hun", "her", "der"],
      parts: makeChoiceDrill().parts,
      also: "der",
      who: "C → A",
      picture_url: "/api/srs/media/ex-picture.png",
    });
    // The sentence around the blanks is shown, so the English is not the cue.
    expect(englishIsTheCue(line)).toBe(false);

    // A question is prompted above its blank, bare: it is not a cue to put into a sentence.
    const q = sayLine(makeGradePlanCard({ kind: "drill", drill: makeQuestionDrill() }), null);
    expect(q.prompt).toEqual(["Er han her?"]);
    expect(englishIsTheCue(q)).toBe(false);
  });

  it("a choice step whose every part is hidden, with no question, has its English as the cue", () => {
    const line = sayLine(
      makeGradePlanCard({
        kind: "drill",
        drill: makeChoiceDrill({ parts: [{ text: "Hun er her.", hidden: true }] }),
      }),
      null,
    );
    expect(englishIsTheCue(line)).toBe(true);
  });

  it("every row that is not a choice step has no choice", () => {
    expect(sayLine(makeGradePlanCard({ text: "dínhi" }), null).choice).toBeNull();
    const sentence = makeGradePlanCard({
      kind: "sentence",
      text: "Maáyo.",
      blank_start: 0,
      blank_end: 3,
    });
    expect(sayLine(sentence, null).choice).toBeNull();
    const drill = makeGradePlanCard({
      kind: "drill",
      drill: makeChoiceDrill({ kind: "substitution", cue: "hun", before: "Han er her." }),
    });
    expect(sayLine(drill, null).choice).toBeNull();
  });

  it("frames a drill's front the same way the Review card does", () => {
    const base = {
      step: 1,
      of: 4,
      answer: "x",
      english: "",
      answer_audio_url: null,
      before_audio_url: null,
      before_cue_audio_url: null,
      ...NO_EXERCISE,
      cue_audio_url: null,
    };
    expect(
      drillFront({
        ...base,
        kind: "substitution",
        cue: "sila",
        before: "Nia siya dinhi.",
        before_cue: null,
      }),
    ).toEqual({ before: "Nia siya dinhi.", cue: "+ sila" });
    expect(
      drillFront({ ...base, kind: "substitution", cue: "sila", before: null, before_cue: null }),
    ).toEqual({
      before: null,
      cue: "sila",
    });
    expect(
      drillFront({
        ...base,
        kind: "transformation",
        cue: "Mokaon ko.",
        before: "Milakaw ko.",
        before_cue: "Molakaw ko.",
      }),
    ).toEqual({ before: "Molakaw ko. → Milakaw ko.", cue: "Mokaon ko. → ?" });
    expect(
      drillFront({ ...base, kind: "true_false", cue: "Nia siya?", before: null, before_cue: null }),
    ).toEqual({
      before: null,
      cue: "Nia siya?",
    });
  });
});

describe("gradeHref / safeBack", () => {
  it("builds the Grade page's link with where to come back to and the lesson's name", () => {
    expect(gradeHref("l1", "/c/c1/l/l1", "Wolff 1 & 2")).toBe(
      "/grade/l1?back=%2Fc%2Fc1%2Fl%2Fl1&title=Wolff+1+%26+2",
    );
  });

  it("accepts only a path on this site as the way back", () => {
    expect(safeBack("/c/c1/l/l1")).toBe("/c/c1/l/l1");
    expect(safeBack(null)).toBe("/");
    expect(safeBack("https://evil.example")).toBe("/");
    expect(safeBack("//evil.example")).toBe("/");
    expect(safeBack("/\\evil.example")).toBe("/");
  });
});

// tunatale-o1ta (owner, 2026-12-10, rule A on the mock page): no Say it row shows another's answer.
// At most one row per sentence, and no row whose cue is a shown row's sentence (or the other way
// round); the most overdue goes first, the rest wait for another day.
describe("oneRowPerSentence", () => {
  const text = "Ákò lang ibílin ning ákong amígo dínhi.";
  const blank = (item_id: number, s: number, e: number, more: Partial<GradePlanCard> = {}) =>
    makeGradePlanCard({
      item_id,
      kind: "sentence",
      direction: "production",
      text,
      line_key: "sent:w:16",
      blank_start: s,
      blank_end: e,
      cue: { speaker: "Ínting", text: "Kay nagdalî man ko." },
      ...more,
    });
  const next = makeGradePlanCard({
    item_id: 20,
    kind: "sentence",
    direction: "production",
    text: "Mag-uná lang ko níya.",
    line_key: "sent:w:17",
    blank_start: 0,
    blank_end: 7,
    cue: { speaker: "Ínting", text },
  });
  const before = makeGradePlanCard({
    item_id: 21,
    kind: "sentence",
    direction: "production",
    text: "Kay nagdalî man ko.",
    line_key: "sent:w:15",
    blank_start: 12,
    blank_end: 15,
    cue: { speaker: "Ínting", text: "Aa, ayáw na lang." },
  });
  const far = makeGradePlanCard({
    item_id: 22,
    kind: "sentence",
    direction: "production",
    text: "Kumústa ka Místir Gamélo?",
    line_key: "sent:w:11",
    cue: { speaker: "Ínting", text: "Kiní si Místir Gamélo." },
  });
  const transcript: TranscriptData = {
    lesson_id: "w",
    key_phrases: [],
    dialogue_lines: [
      {
        role: "male-1",
        sentence: "Kay nagdali man ko.",
        words: [
          makeWordToken({ surface: "Kay" }),
          makeWordToken({ surface: "nagdali" }),
          makeWordToken({ surface: "man" }),
          makeWordToken({ surface: "ko", suffix_punct: ".", srs_item_id: 795 }),
        ],
      },
      {
        role: "male-1",
        sentence: "Ako lang ibilin ning akong amigo dinhi.",
        words: [
          makeWordToken({ surface: "Ako" }),
          makeWordToken({ surface: "lang" }),
          makeWordToken({ surface: "ibilin", srs_item_id: 849 }),
          makeWordToken({ surface: "dinhi", suffix_punct: "." }),
        ],
      },
    ],
  };
  const ids = (rows: GradePlanCard[]) => rows.map((r) => r.item_id);

  it("shows one blank of a sentence and holds the others", () => {
    const got = oneRowPerSentence([blank(1, 16, 20), blank(2, 9, 15), blank(3, 0, 3)], null);
    expect(ids(got.shown)).toEqual([1]);
    expect(got.held).toBe(2);
  });

  it("holds a row whose cue is a shown row's sentence, and one whose sentence is a shown row's cue", () => {
    expect(ids(oneRowPerSentence([blank(1, 16, 20), next], null).shown)).toEqual([1]);
    expect(ids(oneRowPerSentence([next, blank(1, 16, 20)], null).shown)).toEqual([20]);
    expect(ids(oneRowPerSentence([blank(1, 16, 20), before], null).shown)).toEqual([1]);
  });

  it("shows rows that share nothing, and goes by the order given (the plan's, soonest due first)", () => {
    // next's cue is blank 1's sentence, but next and before share nothing: both show without 1.
    const got = oneRowPerSentence([next, before, far, blank(1, 16, 20)], null);
    expect(ids(got.shown)).toEqual([20, 21, 22]);
    expect(got.held).toBe(1);
  });

  it("holds a word row whose line is a shown row's sentence or cue, matched across spellings", () => {
    // The transcript spells the line plain (ibilin); the card spells it marked (ibílin).
    const word = (item_id: number) =>
      makeGradePlanCard({ item_id, kind: "word", direction: "production", text: "x" });
    expect(ids(oneRowPerSentence([blank(1, 16, 20), word(849)], transcript).shown)).toEqual([1]);
    expect(ids(oneRowPerSentence([word(849), blank(1, 16, 20)], transcript).shown)).toEqual([849]);
    // ko's line is blank 1's cue: the row would show ko's whole line above its sentence.
    expect(ids(oneRowPerSentence([word(795), blank(1, 16, 20)], transcript).shown)).toEqual([795]);
  });

  it("reads a word row's line as its sentence card spells it (Mister is Místir)", () => {
    // Live, 2026-12-10: the transcript has "Kini si Mister Gamelo.", the cards "Kiní si Místir
    // Gamélo.": a letter apart, not only accents, so only the plan's line_spellings join them.
    const kini = makeGradePlanCard({ item_id: 585, kind: "word", direction: "production" });
    const after = makeGradePlanCard({
      item_id: 23,
      kind: "sentence",
      direction: "production",
      text: "Kumústa ka Místir Gamélo?",
      cue: { speaker: "Ínting", text: "Kiní si Místir Gamélo." },
    });
    const plain: TranscriptData = {
      lesson_id: "w",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "male-1",
          sentence: "Kini si Mister Gamelo.",
          // The row's word is Mister, which the cue spells Místir: no word match, so only
          // the line's spelling joins them.
          words: [
            makeWordToken({ surface: "Kini" }),
            makeWordToken({ surface: "Mister", srs_item_id: 585 }),
          ],
        },
      ],
    };
    const spellings = { "Kini si Mister Gamelo.": "Kiní si Místir Gamélo." };
    expect(ids(oneRowPerSentence([after, kini], plain, spellings).shown)).toEqual([23]);
    expect(ids(oneRowPerSentence([after, kini], plain).shown)).toEqual([23, 585]); // control
  });

  it("holds a row whose answer another shown row shows in a different sentence", () => {
    // Live, 2026-12-10: "Ádto [na lang] ko." showed Ádto, the answer of "[Ádto] na ko.".
    const lang = makeGradePlanCard({
      item_id: 30,
      kind: "sentence",
      direction: "production",
      text: "Ádto na lang ko. Dághang salámat Místir Abáya.",
      blank_start: 5,
      blank_end: 12,
      cue: { speaker: "Místir Gamélo", text: "Oh, údto na man dìáy kàáyo." },
    });
    const adto = makeGradePlanCard({
      item_id: 31,
      kind: "sentence",
      direction: "production",
      text: "Ádto na ko.",
      blank_start: 0,
      blank_end: 4,
      cue: { speaker: "Ínting", text: "Mag-uná lang ko níya." },
    });
    expect(ids(oneRowPerSentence([lang, adto], null).shown)).toEqual([30]);
    expect(ids(oneRowPerSentence([adto, lang], null).shown)).toEqual([31]);
  });

  it("holds a word row whose word another row shows, and reads the whole answer, not a part", () => {
    const nia = makeGradePlanCard({
      item_id: 801,
      kind: "word",
      direction: "production",
      text: "nîa",
    });
    const shows = makeGradePlanCard({
      item_id: 32,
      kind: "sentence",
      direction: "production",
      text: "Nîa mi dínhi kay nîay ákong amígo.",
      blank_start: 17,
      blank_end: 21,
    });
    const lines: TranscriptData = {
      lesson_id: "w",
      key_phrases: [],
      dialogue_lines: [
        {
          role: "female-1",
          sentence: "Nia man.",
          words: [
            makeWordToken({ surface: "Nia", srs_item_id: 801 }),
            makeWordToken({ surface: "man", suffix_punct: "." }),
          ],
        },
      ],
    };
    expect(ids(oneRowPerSentence([shows, nia], lines).shown)).toEqual([32]);
    // A word in no line is still its own answer: held where a shown row shows it.
    expect(ids(oneRowPerSentence([shows, nia], null).shown)).toEqual([32]);
    // Control: "na lang" is not given away by a row showing "na" and "lang" apart.
    const naLang = makeGradePlanCard({
      item_id: 33,
      kind: "sentence",
      direction: "production",
      text: "Ádto na lang ko.",
      blank_start: 5,
      blank_end: 12,
    });
    const apart = makeGradePlanCard({
      item_id: 34,
      kind: "sentence",
      direction: "production",
      text: "Kay na ko lang.",
      blank_start: 0,
      blank_end: 3,
    });
    expect(ids(oneRowPerSentence([apart, naLang], null).shown)).toEqual([34, 33]);
  });

  it("never holds a row whose answer has no words: an empty run would match every row", () => {
    const dash = makeGradePlanCard({
      item_id: 35,
      kind: "word",
      direction: "production",
      text: "—",
    });
    const any = makeGradePlanCard({
      item_id: 36,
      kind: "sentence",
      direction: "production",
      text: "Kiníng, kùán—Day.",
      blank_start: 0,
      blank_end: 6,
    });
    expect(ids(oneRowPerSentence([any, dash], null).shown)).toEqual([36, 35]);
  });

  it("never holds a word in no line, a drill, or a recognition row, and none of them holds another", () => {
    const loose = makeGradePlanCard({ item_id: 40, kind: "word", direction: "production" });
    const drill = makeGradePlanCard({
      item_id: 41,
      kind: "drill",
      direction: "production",
      text,
      drill: makeQuestionDrill(),
    });
    const understand = { ...blank(42, 9, 15), direction: "recognition" as const };
    const got = oneRowPerSentence([loose, drill, understand, blank(1, 16, 20)], transcript);
    expect(ids(got.shown)).toEqual([40, 41, 42, 1]);
    expect(got.held).toBe(0);
  });
});
