/**
 * Every exercise kind the backend can send has its own form on the Grade page (tunatale-frl5.1, oracle A4):
 * its row under New cards (DrillOffers) and its Say it line (sayLine). The kinds are read from the committed
 * OpenAPI schema, whose list is `backend/app/exercises/types.py`, so a new kind fails here until it is drawn.
 */
import { createRawSnippet } from "svelte";
import { render } from "@testing-library/svelte";
import { describe, expect, it } from "vitest";
import schema from "#lib/api-schema.json";
import DrillOffers from "#lib/components/DrillOffers.svelte";
import { sayLine } from "#lib/grading/grade.js";
import { suggestionsOf, type DrillSuggestion } from "#lib/grading/newCards.js";
import {
  makeChoiceDrill,
  makeDrillSuggestion,
  makeGradePlan,
  makeGradePlanCard,
} from "../../test/factories";

const KINDS: string[] = schema.components.schemas.ItemDrill.properties.kind.enum;

type Offered = ReturnType<typeof makeDrillSuggestion>["drill"];
interface Form {
  drill: Partial<Offered>;
  /** The New cards row, a string per part. */
  row: string[];
  /** The Say it prompt above the hidden answer. */
  prompt: string[];
}

const FORMS: Record<string, Form> = {
  substitution: {
    drill: { cue: "hun", before: "Han er her.", answer: "Hun er her." },
    row: ["Say it with the new word. 16 steps", "Han er her. + hun", "→ Hun er her."],
    prompt: ["Han er her.", "+ hun"],
  },
  transformation: {
    drill: {
      cue: "Dette er huset.",
      before_cue: "Det er bra.",
      before: "Er det bra?",
      answer: "Er dette huset?",
    },
    row: ["Change the sentence. 16 steps", "Dette er huset.", "→ Er dette huset?"],
    prompt: ["Det er bra. → Er det bra?", "Dette er huset. → ?"],
  },
  true_false: {
    drill: { cue: "Oslo er i Norge.", before: null, answer: "Ja." },
    row: ["True or false? 16 steps", "Oslo er i Norge.", "→ Ja."],
    prompt: ["Oslo er i Norge."],
  },
  question_answer: {
    drill: { cue: "Hvor er hun?", before: null, answer: "Hun er her.", english: "She is here." },
    row: ["Hvor er hun?", "→ Hun er her.", "She is here."],
    prompt: ["Hvor er hun?"],
  },
  choice: {
    drill: makeChoiceDrill({ cue: "Hvem?" }),
    row: ["Fill the gap. 3 steps", "hanhunherder", "Hvem? Hun er her i dag."],
    prompt: ["Hvem?"],
  },
};

const toggle = createRawSnippet<[DrillSuggestion]>(() => ({ render: () => "<i></i>" }));

describe("A4: each exercise kind has its own form", () => {
  it("draws the schema's kinds, no more and no fewer", () => {
    expect(Object.keys(FORMS).toSorted()).toEqual(KINDS.toSorted());
  });

  it.each(KINDS)("%s", (kind) => {
    const form = FORMS[kind];
    const offer = makeDrillSuggestion({ drill: { ...form.drill, kind: kind as Offered["kind"] } });
    const plan = makeGradePlan().suggestions;
    const drills = suggestionsOf({ ...plan, words: [], contrast: [], drills: [offer] });
    const { container } = render(DrillOffers, {
      props: { drills: drills as DrillSuggestion[], someFit: true, toggle },
    });
    const parts = [...container.querySelectorAll(".what > *")];
    expect(parts.map((e) => e.textContent!.replace(/\s+/g, " ").trim())).toEqual(form.row);

    const line = sayLine(makeGradePlanCard({ drill: offer.drill }), null);
    expect(line.prompt).toEqual(form.prompt);
    expect(line.hidden).toBe(offer.drill.answer);
    expect(line.choice !== null).toBe(kind === "choice");
  });
});
