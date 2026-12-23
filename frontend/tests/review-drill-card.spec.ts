import { rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { test, expect } from "./fixtures";
import { BACKEND, CANNED_STORY, backendAvailable, cardSet, resetSRSItems, textContrast } from "./helpers";

// Core journey (test-tiers.md door 1): a lesson's drill card, minted by the
// real listen route and served by the real review queue, reviewed on the real
// Review page. PR #421 shipped the drill payload with no component reading it,
// so this card showed a bare "[...]" while every backend test was green
// (fixed in #427). A new card kind adds its card to this journey (AGENTS.md
// § "Work the learner sees is done at the screen").
//
// Invented Norwegian drill (the course text never enters the public repo); the
// strings are opaque to the drill card, so the Slovene curriculum the e2e
// backend serves carries it unchanged.

const SUBSTITUTION = {
  kind: "substitution",
  model: "Han er her.",
  model_written: "Hán er her.",
  speaker: "male-1",
  steps: [
    {
      cue: "hun",
      answer: "Hun er her.",
      cue_written: "hún",
      answer_written: "Hún er her.",
      english: "She is here.",
    },
    { cue: "de", answer: "De er her." },
    { cue: "der", answer: "De er der." },
    { cue: "vi", answer: "Vi er der.", english: "We are there." },
  ],
};

test.beforeEach(async ({ request }) => {
  if (await backendAvailable(request)) await resetSRSItems(request);
});

/** Words the line-card test declined: they go on the ignore list, which resetSRSItems does not clear. */
let declinedWords: string[] = [];
test.afterEach(async ({ request }) => {
  if (!declinedWords.length || !(await backendAvailable(request))) return;
  for (const lemma of declinedWords) {
    const restored = await request.delete(`${BACKEND}/api/srs/ignored-lemmas`, {
      params: { lemma, language_code: "sl" },
    });
    expect(restored.ok(), `restoring ${lemma}: ${await restored.text()}`).toBe(true);
  }
  declinedWords = [];
});

test("review: a drill card shows its step and cue, then its answer", async ({ page, request }) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");

  const topic = "e2e drill card review";
  const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic,
      language_code: "sl",
      cefr_level: "A1",
      days: [
        {
          day: 1,
          title: "Drills",
          focus: topic,
          collocations: ["Han er her."],
          learning_objective: "drill",
          story_guidance: "drill",
        },
      ],
    },
  });
  expect(curr.ok(), await curr.text()).toBe(true);
  const { id: curriculumId } = await curr.json();

  const story = {
    title: "Drills",
    drills: [SUBSTITUTION],
    cards: { set: cardSet("e2e-drill"), items: [{ kind: "drill", drill: 1, role: "male-1" }] },
  };
  const imp = await request.post(`${BACKEND}/api/story/import`, {
    data: { curriculum_id: curriculumId, day: 1, story },
  });
  expect(imp.ok(), await imp.text()).toBe(true);
  const { id: lessonId } = await imp.json();

  // The Grade Save mints the lesson's card list (as the retired listen did).
  const listen = await request.post(`${BACKEND}/api/srs/content/${lessonId}/grade`, {
    data: {},
  });
  expect(listen.ok(), await listen.text()).toBe(true);

  await page.goto("/review");
  const card = page.locator(".drill-card");

  // Front (h0q3.81: the TT Sentence note, drawn as Anki draws it): the step label from the note,
  // the sentence before it and the cue; never the answer, never its English.
  await expect(card.locator(".tt-them .tt-who")).toHaveText("1 / 4", { timeout: 10000 });
  await expect(card.locator(".tt-them .tt-text")).toHaveText("Hán er her.+ hún");
  await expect(card).not.toContainText("Hún er her.");
  // Nor its English (h0q3.63): it is in the answer's bubble, and the notetype's CSS hides it here.
  await expect(card.getByText("She is here.")).toBeHidden();

  // Back: the answer, once.
  await page.getByRole("button", { name: "Show" }).click();
  await expect(card.locator(".tt-back .tt-line .tt-text")).toHaveText("Hún er her.She is here.");
  await expect(card.locator(".tt-line")).toHaveCount(1);
  await expect(card.locator(".tt-line .tt-pe")).toBeVisible();

  // The answer reads in both themes (qcj3): 4.5 is WCAG's floor for text.
  for (const theme of ["light", "dark"] as const) {
    const ratios = await textContrast(
      page,
      ".drill-card .tt-line .cloze, .drill-card .tt-line .tt-pe",
      theme,
    );
    expect(ratios.length, theme).toBe(2);
    for (const r of ratios) expect(r, theme).toBeGreaterThanOrEqual(4.5);
  }
});

// Lesson line cards (h0q3.81 oracles 7 and 8): the dialogue as the note lays it out. Your line's
// bubble sits right and the cue's left; a cue the same person said sits right too. The blank, its
// gloss box and the English read in both themes. Invented Slovene on CANNED_STORY's scene.
const LINES_STORY = {
  ...CANNED_STORY,
  scenes: [
    {
      label: "At the Café",
      lines: [
        { speaker: "female-1", text: "Dober dan!", translation: "Good day!" },
        { speaker: "male-1", text: "Prosim kavo.", translation: "A coffee please." },
        { speaker: "male-1", text: "In vodo.", translation: "And water." },
      ],
    },
  ],
  cards: {
    set: "e2e-lines",
    items: [
      {
        // A scene's opener: its picture where a cue would be, its English label on the back only (h0q3.62).
        kind: "sentence",
        line: 1,
        speaker: "Ana",
        role: "female-1",
        text: "Dober dan!",
        spoken: "Dober dan!",
        english: "Good day!",
        glosses: [{ word: "dan", gloss: "day" }],
        cue: null,
        picture: "e2e-lineart.svg",
        scene: "At the Café",
        whole: true,
        blanks: [],
      },
      {
        kind: "sentence",
        line: 2,
        speaker: "Per",
        role: "male-1",
        text: "Prosim kavo.",
        spoken: "Prosim kavo.",
        english: "A coffee please.",
        glosses: [{ word: "Prosim", gloss: "please" }],
        cue: {
          speaker: "Ana",
          role: "female-1",
          text: "Dober dan!",
          spoken: "Dober dan!",
          english: "Good day!",
          glosses: [],
        },
        whole: false,
        blanks: [{ form: "kavo", gloss: "coffee" }],
      },
      {
        kind: "sentence",
        line: 3,
        speaker: "Per",
        role: "male-1",
        text: "In vodo.",
        spoken: "In vodo.",
        english: "And water.",
        glosses: [{ word: "vodo", gloss: "water" }],
        cue: {
          speaker: "Per",
          role: "male-1",
          text: "Prosim kavo.",
          spoken: "Prosim kavo.",
          english: "A coffee please.",
          glosses: [],
        },
        whole: true,
        blanks: [],
      },
    ],
  },
};

/** How far each bubble sits from the card's left and right edges, in px. */
const edges = (page: import("@playwright/test").Page, turn: ".tt-them" | ".tt-you") =>
  page.locator(`.drill-card ${turn} .tt-bubble`).evaluate((b) => {
    const card = b.closest(".tt-card")!.getBoundingClientRect();
    const r = b.getBoundingClientRect();
    return { left: r.left - card.left, right: card.right - r.right };
  });

test("review: a lesson line card is a dialogue, and its blank, gloss and English read in both themes", async ({
  page,
  request,
}) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  await page.setViewportSize({ width: 390, height: 844 });
  const topic = "e2e line cards";
  const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic,
      language_code: "sl",
      cefr_level: "A1",
      days: [
        {
          day: 1,
          title: "Lines",
          focus: topic,
          collocations: ["dober dan"],
          learning_objective: "lines",
          story_guidance: "lines",
        },
      ],
    },
  });
  expect(curr.ok(), await curr.text()).toBe(true);
  const imp = await request.post(`${BACKEND}/api/story/import`, {
    data: { curriculum_id: (await curr.json()).id, day: 1, story: LINES_STORY },
  });
  expect(imp.ok(), await imp.text()).toBe(true);
  // The study mark, with every word suggestion declined: nothing asks the model for a gloss
  // (grade-sentence-mining.spec.ts does the same, and restores the ignore list after).
  const planUrl = `${BACKEND}/api/srs/content/${(await imp.json()).id}/grade-plan`;
  const plan = await (await request.get(planUrl)).json();
  declinedWords = plan.suggestions.words.map((w: { key: string }) => w.key);
  const declined = [
    ...declinedWords.map((key) => ({ kind: "word", key })),
    ...plan.suggestions.contrast.map((c: { form: string }) => ({ kind: "contrast", key: c.form })),
  ];
  const studied = await request.post(planUrl.replace("/grade-plan", "/grade"), {
    data: { declined },
  });
  expect(studied.ok(), await studied.text()).toBe(true);

  await servePicture(page);
  await page.goto("/review");
  const card = page.locator(".drill-card");
  const seen: string[] = [];
  for (let n = 0; n < 3; n++) {
    await expect(page.getByRole("button", { name: "Show" })).toBeVisible({ timeout: 10000 });
    const cue = (await card.locator(".tt-them").count())
      ? await card.locator(".tt-them .tt-text").textContent()
      : null;
    if (cue === null) {
      seen.push("opener");
      // The picture stands in for the cue; its English scene label stays off the front.
      await expect(card.locator(".tt-front .tt-pic img")).toBeVisible();
      await expect(card.locator(".tt-front .tt-scene")).toBeHidden();
      await page.getByRole("button", { name: "Show" }).click();
      await expect(card.locator(".tt-back .tt-scene")).toBeVisible();
      await expect(card.locator(".tt-back .tt-scene")).toHaveText("At the Café");
      for (const theme of ["light", "dark"] as const) {
        const ratios = await textContrast(page, ".drill-card .tt-back .tt-scene", theme);
        expect(ratios.length, theme).toBe(1);
        expect(ratios[0], theme).toBeGreaterThanOrEqual(4.5);
      }
    } else if (cue === "Dober dan!") {
      seen.push("blank");
      // Ana's cue on the left, Per's line on the right.
      const them = await edges(page, ".tt-them");
      const you = await edges(page, ".tt-you");
      expect(them.left, "cue left").toBeLessThan(1);
      expect(them.right, "cue left").toBeGreaterThan(20);
      expect(you.right, "your line right").toBeLessThan(1);
      expect(you.left, "your line right").toBeGreaterThan(20);
      for (const theme of ["light", "dark"] as const) {
        for (const r of await textContrast(page, ".drill-card .tt-front .cloze", theme))
          expect(r, theme).toBeGreaterThanOrEqual(4.5);
      }
      await page.getByRole("button", { name: "Show" }).click();
      // The blank's gloss box shows on the back, and it and the English read in both themes.
      await expect(card.locator('.tt-bg[data-c="2"]')).toBeVisible();
      await expect(card.locator('.tt-bg[data-c="2"]')).toHaveText("kavo coffee");
      for (const theme of ["light", "dark"] as const) {
        const ratios = await textContrast(
          page,
          '.drill-card .tt-back .cloze, .drill-card .tt-bg[data-c="2"] b, .drill-card .tt-bg[data-c="2"], .drill-card .tt-back > .tt-en',
          theme,
        );
        expect(ratios.length, theme).toBe(4);
        for (const r of ratios) expect(r, theme).toBeGreaterThanOrEqual(4.5);
      }
    } else {
      expect(cue).toBe("Prosim kavo.");
      seen.push("same");
      // Per said the cue too: it sits right, like his own line.
      const them = await edges(page, ".tt-them");
      expect(them.right, "same speaker right").toBeLessThan(1);
      expect(them.left, "same speaker right").toBeGreaterThan(20);
      await page.getByRole("button", { name: "Show" }).click();
    }
    await expect(card.locator(".tt-line")).toHaveCount(1);
    await page.getByRole("button", { name: "Good" }).click();
  }
  expect(seen.sort()).toEqual(["blank", "opener", "same"]);
});

// A cue two cards share (tunatale-fo9q): "Ja." cues lines 3 and 6, so the import gives each
// card the line before its cue, and the front shows it first and small. Invented Slovene.
const SHARED_LINES = [
  { speaker: "female-1", character: "Ana", text: "Greš domov?", translation: "Are you going home?" },
  { speaker: "male-1", character: "Per", text: "Ja.", translation: "Yes." },
  { speaker: "female-1", character: "Ana", text: "Dobro.", translation: "Good." },
  { speaker: "male-1", character: "Per", text: "Si lačna?", translation: "Are you hungry?" },
  { speaker: "female-1", character: "Ana", text: "Ja.", translation: "Yes." },
  { speaker: "male-1", character: "Per", text: "Potem jemo.", translation: "Then we eat." },
];
const sharedItem = (line: number, cue: number) => {
  const who = (n: number) => SHARED_LINES[n - 1].character;
  const at = (n: number) => SHARED_LINES[n - 1];
  return {
    kind: "sentence",
    line,
    speaker: who(line),
    role: at(line).speaker,
    text: at(line).text,
    spoken: at(line).text,
    english: at(line).translation,
    glosses: [],
    cue: {
      speaker: who(cue),
      role: at(cue).speaker,
      text: at(cue).text,
      spoken: at(cue).text,
      english: at(cue).translation,
      glosses: [],
    },
    whole: true,
    blanks: [],
  };
};
const SHARED_STORY = {
  ...CANNED_STORY,
  scenes: [{ label: "Doma", lines: SHARED_LINES }],
  cards: { set: "e2e-shared", items: [sharedItem(3, 2), sharedItem(6, 5)] },
};

test("review: a cue another card shares shows the line before it, first and small", async ({
  page,
  request,
}) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  await page.setViewportSize({ width: 390, height: 844 });
  const topic = "e2e shared cue";
  const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic,
      language_code: "sl",
      cefr_level: "A1",
      days: [
        {
          day: 1,
          title: "Shared",
          focus: topic,
          collocations: ["ja"],
          learning_objective: "shared",
          story_guidance: "shared",
        },
      ],
    },
  });
  expect(curr.ok(), await curr.text()).toBe(true);
  const imp = await request.post(`${BACKEND}/api/story/import`, {
    data: { curriculum_id: (await curr.json()).id, day: 1, story: SHARED_STORY },
  });
  expect(imp.ok(), await imp.text()).toBe(true);
  const planUrl = `${BACKEND}/api/srs/content/${(await imp.json()).id}/grade-plan`;
  const plan = await (await request.get(planUrl)).json();
  declinedWords = plan.suggestions.words.map((w: { key: string }) => w.key);
  const declined = [
    ...declinedWords.map((key) => ({ kind: "word", key })),
    ...plan.suggestions.contrast.map((c: { form: string }) => ({ kind: "contrast", key: c.form })),
  ];
  const studied = await request.post(planUrl.replace("/grade-plan", "/grade"), {
    data: { declined },
  });
  expect(studied.ok(), await studied.text()).toBe(true);

  await page.goto("/review");
  const card = page.locator(".drill-card");
  const seen: string[] = [];
  for (let n = 0; n < 2; n++) {
    await expect(page.getByRole("button", { name: "Show" })).toBeVisible({ timeout: 10000 });
    const before = card.locator(".tt-front .tt-them .tt-before");
    await expect(before).toHaveCount(1);
    const earlier = (await before.textContent())!;
    seen.push(earlier);
    // The earlier line, then the cue, in one bubble; the earlier one smaller.
    await expect(card.locator(".tt-front .tt-them .tt-text")).toHaveText(`${earlier}Ja.`);
    const size = (sel: string) =>
      card.locator(sel).evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
    expect(await size(".tt-front .tt-them .tt-before")).toBeLessThan(
      await size(".tt-front .tt-them .tt-text"),
    );
    for (const theme of ["light", "dark"] as const) {
      const ratios = await textContrast(page, ".drill-card .tt-front .tt-before", theme);
      expect(ratios.length, theme).toBe(1);
      expect(ratios[0], theme).toBeGreaterThanOrEqual(4.5);
    }
    await page.getByRole("button", { name: "Show" }).click();
    await expect(card.locator(".tt-line")).toHaveCount(1);
    await page.getByRole("button", { name: "Good" }).click();
  }
  // Each earlier line names who said it (the scene line's character): the line before ITS "Ja.".
  expect(seen.sort()).toEqual(["Ana Greš domov?", "Per Si lačna?"]);
});

// Exercise cards (tunatale-h0q3.83, oracle W1-W3 of design-h0q3.45-exercise-cards-2026-12.md):
// three choice cards from one lesson, minted and served by the real backend, drawn on the
// real Review page at a phone's width, then the same rows on the Grade page.
// Invented Norwegian; the picture is served by the test, black line art on white.
const PICTURE = "e2e-lineart.svg";
const PICTURE_SVG =
  '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="400" viewBox="0 0 600 400">' +
  '<rect width="600" height="400" fill="#fff"/><path d="M40 360 L300 40 L560 360 Z" fill="none" stroke="#000" stroke-width="6"/></svg>';
const EXERCISES = [
  {
    kind: "choice",
    title: "Bok 1 · exercise IV",
    grammar: "1 A 2",
    choices: ["han", "hun", "her", "der"],
    picture: PICTURE,
    steps: [
      {
        item: 1,
        answer: "[Hun] er [her] i dag.",
        also: "der",
        who: "C → A",
        english: "She is here today.",
      },
    ],
  },
  {
    kind: "choice",
    title: "Bok 1 · exercise V",
    grammar: "1 B",
    choices: ["hjem", "ute"],
    // A blank inside a word (Cebuano's [kirí]ng): the mark must sit flush against its suffix.
    steps: [{ item: 2, answer: "Han er [hjem]me nå.", english: "He is at home now." }],
  },
  {
    kind: "choice",
    title: "Bok 1 · exercise VI",
    grammar: "1 C",
    choices: ["nei", "ikke", "ingen"],
    steps: [{ item: 3, cue: "Er han ute?", answer: "[Nei.]", english: "Is he out? No." }],
  },
];
/** What each card's front must say, and must not, in the order of EXERCISES (told apart by the first choice). */
const FRONTS = [
  {
    english: "She is here today.",
    where: "Bok 1 · exercise IV, item 1 · grammar 1 A 2",
    hidden: ["Hun", "her"],
    gaps: 2,
  },
  {
    english: "He is at home now.",
    where: "Bok 1 · exercise V, item 2 · grammar 1 B",
    hidden: ["hjem"],
    gaps: 1,
  },
  {
    english: "Is he out? No.",
    where: "Bok 1 · exercise VI, item 3 · grammar 1 C",
    hidden: ["Nei."],
    gaps: 1,
  },
];

/** The three exercise cards' lesson, imported and listened to, so its rows are minted NEW. */
async function importExercises(
  request: import("@playwright/test").APIRequestContext,
): Promise<string> {
  const topic = "e2e exercise cards";
  const curr = await request.post(`${BACKEND}/api/curriculum/import`, {
    data: {
      topic,
      language_code: "sl",
      cefr_level: "A1",
      days: [
        {
          day: 1,
          title: "Exercises",
          focus: topic,
          collocations: ["Hun er her."],
          learning_objective: "exercise",
          story_guidance: "exercise",
        },
      ],
    },
  });
  expect(curr.ok(), await curr.text()).toBe(true);
  // A lesson of exercises alone is refused (it has no drills, phrases or scenes); Wolff's go into
  // practice lessons that have drills. The drill has no card-list item, so it mints no card.
  const story = {
    title: "Exercises",
    drills: [SUBSTITUTION],
    exercises: EXERCISES,
    cards: {
      set: cardSet("e2e-ex"),
      items: EXERCISES.map((_, i) => ({ kind: "exercise", exercise: i + 1, role: "female-1" })),
    },
  };
  const imp = await request.post(`${BACKEND}/api/story/import`, {
    data: { curriculum_id: (await curr.json()).id, day: 1, story },
  });
  expect(imp.ok(), await imp.text()).toBe(true);
  const { id: lessonId } = await imp.json();
  const listen = await request.post(`${BACKEND}/api/srs/content/${lessonId}/grade`, {
    data: {},
  });
  expect(listen.ok(), await listen.text()).toBe(true);

  return lessonId;
}

// The Review card draws the note sync writes, and a note names a picture only when it is in TT's
// media dir (the phone could not get it otherwise, h0q3.81). The backend's media dir is the
// developer's real one: one file, named for this spec, written before and removed after.
const PICTURE_ON_DISK = path.resolve(process.cwd(), "../backend/media", PICTURE);
test.beforeAll(() => writeFileSync(PICTURE_ON_DISK, PICTURE_SVG));
test.afterAll(() => rmSync(PICTURE_ON_DISK, { force: true }));

function servePicture(page: import("@playwright/test").Page) {
  return page.route(`**/api/srs/media/${PICTURE}`, (route) =>
    route.fulfill({ status: 200, contentType: "image/svg+xml", body: PICTURE_SVG }),
  );
}

const pageOverflow = (page: import("@playwright/test").Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test("review: exercise cards show choices and gaps, then the marked answer", async ({
  page,
  request,
}) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  await page.setViewportSize({ width: 390, height: 844 });
  await servePicture(page);
  await importExercises(request);

  await page.goto("/review");
  const card = page.locator(".drill-card");
  const seen = new Set<number>();
  for (let n = 0; n < FRONTS.length; n++) {
    // The next card is up once its Show is (the graded card leaves first).
    await expect(page.getByRole("button", { name: "Show" })).toBeVisible({ timeout: 10000 });
    await expect(card.locator(".tt-choices")).toBeVisible();
    const which = await card.locator(".tt-choices span").first().textContent();
    const k = ["han", "hjem", "nei"].indexOf(which ?? "");
    expect(k, `an unexpected card: ${which}`).toBeGreaterThanOrEqual(0);
    seen.add(k);
    const f = FRONTS[k];

    // W1: the blanks are elements, and no hidden word is on the front outside the choices.
    await expect(card.locator(".tt-front .tt-fill .cloze")).toHaveCount(f.gaps);
    const outside = await card.locator(".prompt").evaluate((el) => {
      const copy = el.cloneNode(true) as Element;
      copy.querySelectorAll(".tt-choices").forEach((c) => c.remove());
      return copy.textContent!;
    });
    for (const h of f.hidden) expect(outside, h).not.toContain(h);
    // W3: no text node on the front is English; the step count ("1 / 1") is the one exception.
    const texts = await card.locator(".prompt").evaluate((el) => {
      const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      const out: string[] = [];
      while (w.nextNode())
        if (w.currentNode.textContent!.trim()) out.push(w.currentNode.textContent!.trim());
      return out;
    });
    for (const t of texts) {
      if (/^\d+ \/ \d+$/.test(t)) continue;
      // Containment one way only: a one-word chip ("her") is a substring of English ("here").
      expect(t, "English on the front").not.toContain(f.english);
      expect(t, "the source line on the front").not.toContain(f.where);
    }
    // 390px: nothing pushes the page sideways.
    expect(await pageOverflow(page)).toBeLessThanOrEqual(0);

    if (k === 0) {
      // The picture and who speaks; line art inverts on the dark theme only.
      const img = card.locator("img.tt-lineart");
      await expect(img).toBeVisible();
      await expect(card.locator(".tt-you .tt-who")).toHaveText("C → A");
      const filters = await page.evaluate(() => {
        const el = document.querySelector(".drill-card img.tt-lineart")!;
        const read = (theme: string) => {
          document.documentElement.setAttribute("data-theme", theme);
          return getComputedStyle(el).filter;
        };
        const was = document.documentElement.getAttribute("data-theme");
        const out = { light: read("light"), dark: read("dark") };
        if (was) document.documentElement.setAttribute("data-theme", was);
        else document.documentElement.removeAttribute("data-theme");
        return out;
      });
      expect(filters).toEqual({ light: "none", dark: "invert(0.88)" });
    }
    if (k === 2)
      await expect(card.locator(".tt-them .tt-text > span").first()).toHaveText("Er han ute?");

    // After Show the hidden words are marked in the sentence, and the back says where it is from.
    await page.getByRole("button", { name: "Show" }).click();
    await expect(card.locator(".tt-back .tt-fill .cloze")).toHaveText(f.hidden);
    await expect(card.locator(".tt-en")).toContainText(f.english);
    await expect(card.locator(".tt-where")).toHaveText(f.where);
    if (k === 0) await expect(card.locator(".tt-also")).toHaveText("also der");
    if (k === 1) {
      // The mark's padding once opened a space-wide gap: "kirí ng" for "kiríng". Letter to
      // letter, since an inline box's own rect includes its padding.
      const gap = await card.locator(".tt-back .tt-fill .cloze").evaluate((mark) => {
        const glyph = (node: Node, at: number) => {
          const r = document.createRange();
          r.setStart(node, at);
          r.setEnd(node, at + 1);
          return r.getBoundingClientRect();
        };
        const last = mark.lastChild!;
        // The first letter after the mark (Svelte leaves empty text nodes between).
        const walk = document.createTreeWalker(mark.parentElement!, NodeFilter.SHOW_TEXT);
        walk.currentNode = last;
        let next = walk.nextNode();
        while (next && !next.textContent) next = walk.nextNode();
        return glyph(next!, 0).left - glyph(last, last.textContent!.length - 1).right;
      });
      expect(Math.abs(gap)).toBeLessThan(1);
    }
    await page.getByRole("button", { name: "Good" }).click();
  }
  expect([...seen].sort()).toEqual([0, 1, 2]);
});

test("grade: exercise rows show choices and gaps, the answers hidden until a gap is tapped", async ({
  page,
  request,
}) => {
  test.skip(!(await backendAvailable(request)), "Backend not available");
  await page.setViewportSize({ width: 390, height: 844 });
  await servePicture(page);
  const lessonId = await importExercises(request);
  // A NEW card is never a Grade row, and one graded in Review waits out its learning step. A
  // card put into learning is due today, so the page grades it now (as review-pressure does).
  const queue = await (await request.get(`${BACKEND}/api/srs/review-queue?session_start=1`)).json();
  const ids = queue.queue
    .filter((i: { drill: { kind: string } | null }) => i.drill?.kind === "choice")
    .map((i: { id: number }) => i.id);
  expect(ids).toHaveLength(3);
  for (const id of ids) {
    const r = await request.post(`${BACKEND}/api/srs/items/${id}/state`, {
      data: { state: "learning" },
    });
    expect(r.ok(), await r.text()).toBe(true);
  }

  await page.goto(`/grade/${lessonId}`);
  await page.getByRole("tab", { name: /Say it/ }).click();
  const row = page.locator('[data-row-text="Hun er her i dag."]');
  await expect(row.locator(".choice")).toHaveText(["han", "hun", "her", "der"], { timeout: 10000 });
  await expect(row.locator(".say .gap")).toHaveCount(2);
  await expect(row.locator(".say")).not.toContainText("Hun");
  // The picture is held to 160px: loaded at its own 400 first, or a broken image passes for free.
  const img = row.locator("img.lineart");
  await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.naturalHeight)).toBe(400);
  expect((await img.boundingBox())!.height).toBeLessThanOrEqual(160);
  await expect(row.locator(".who")).toHaveText("C → A");
  await row.locator(".say .gap").first().click();
  await expect(row.locator(".say mark")).toHaveText(["Hun", "her"]);
  await expect(row.locator(".also")).toHaveText("also der");
  const question = page.locator('[data-row-text="Nei."]');
  await expect(question.locator(".prompt")).toHaveText("Er han ute?");
  await expect(question.locator(".say .gap")).toHaveCount(1);
  await expect(question).not.toContainText("Nei.");
  expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
});
