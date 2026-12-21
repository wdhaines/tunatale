import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render } from "@testing-library/svelte";
import type { Cue } from "#lib/api.js";
import type { PlaybackController } from "#lib/playback/playbackController.svelte.js";
import type { StoryDrill } from "#lib/playback/sectionLine.js";
import { englishFor } from "#lib/i18n/labelReveal.js";
import { captionBlurPref } from "#lib/stores/captionBlurPref.svelte.js";
import ReadDrillSteps from "./ReadDrillSteps.svelte";

// One story drill written out on its Read tab (tunatale-cs3p slice 3).

function cue(index: number, role: string, text: string, target: number | null): Cue {
  return {
    index,
    start_ms: index * 1000,
    end_ms: index * 1000 + 800,
    section_index: 0,
    section_type: "affix_drill",
    phrase_index: index,
    role,
    language_code: "ceb",
    text,
    ref: target === null ? null : { kind: "drill", target_index: target },
  };
}

const opener = cue(1, "narrator", "Change the sentence.", 0);
const model = cue(2, "model", "Nia siya dinhi.", 0);
const p1 = cue(3, "prompt", "si Huwan", 1);
const a1 = cue(4, "answer", "Nia si Huwan dinhi.", 1);
const p2 = cue(5, "prompt", "sila", null); // a cue with no ref: seek to it instead
const drill: StoryDrill = {
  opener,
  note: "",
  model,
  label: model.text,
  examples: [],
  start: null,
  steps: [
    { prompt: p1, answer: a1 },
    { prompt: p2, answer: null },
  ],
};

function controller(current: Cue | null = null): PlaybackController {
  return {
    currentCue: current,
    playRef: vi.fn(),
    playCue: vi.fn(),
  } as unknown as PlaybackController;
}

beforeEach(() => {
  localStorage.clear();
  captionBlurPref.set(true);
});

// tunatale-h0q3.109: the steps the drill does for the learner, before their own.
const e1 = cue(6, "shown_cue", "ako", 0);
const ea1 = cue(7, "shown_answer", "Nia ko dinhi.", 0);
const withExample: StoryDrill = { ...drill, examples: [{ prompt: e1, answer: ea1 }] };

describe("ReadDrillSteps: the steps shown first (tunatale-h0q3.109)", () => {
  it("lists them first, each marked as an example, its answer in plain sight", () => {
    const { container, getAllByRole } = render(ReadDrillSteps, {
      props: { drill: withExample, controller: null },
    });
    const items = [...container.querySelectorAll(".steps li")];
    expect(items.map((li) => li.classList.contains("example"))).toEqual([true, false, false]);
    expect(items[0].querySelector(".example-label")!.textContent).toBe("Example");
    expect(items[0].querySelector(".cue")!.textContent).toContain("ako");
    expect(items[0].querySelector(".answer")!.textContent).toBe("Nia ko dinhi.");
    // Captions are blurred: only the learner's own answer hides behind a tap.
    expect(getAllByRole("button", { name: "Show the answer" })).toHaveLength(1);
  });

  it("plays an example from its own cue", async () => {
    const ctrl = controller();
    const { container } = render(ReadDrillSteps, {
      props: { drill: withExample, controller: ctrl },
    });
    await fireEvent.click(container.querySelector(".example .play")!);
    expect(ctrl.playCue).toHaveBeenLastCalledWith("affix_drill", e1);
  });

  it("a drill with no examples marks none (control)", () => {
    const { container } = render(ReadDrillSteps, { props: { drill, controller: null } });
    expect(container.querySelectorAll(".example")).toHaveLength(0);
  });
});

describe("ReadDrillSteps: the sentence the learner starts from (tunatale-3rhp)", () => {
  const start = cue(8, "start_sentence", "Nia ko dinhi.", 0);

  it("stands between the examples and the learner's steps, in plain sight and playable", async () => {
    const ctrl = controller();
    const { container } = render(ReadDrillSteps, {
      props: { drill: { ...withExample, start }, controller: ctrl },
    });
    const items = [...container.querySelectorAll(".steps li")];
    expect(items.map((li) => li.className.replace(/\s*svelte-\S+/, ""))).toEqual([
      "example",
      "start",
      "",
      "",
    ]);
    expect(items[1].querySelector(".example-label")!.textContent).toBe("Start from");
    expect(items[1].querySelector(".answer")!.textContent).toBe("Nia ko dinhi.");
    await fireEvent.click(items[1].querySelector(".play")!);
    expect(ctrl.playCue).toHaveBeenLastCalledWith("affix_drill", start);
  });

  it("alone lights up while it plays: it is an item of its own", () => {
    const own = cue(8, "start_sentence", "Nia ko dinhi.", 1);
    const learners = { prompt: cue(9, "prompt", "sila", 2), answer: null };
    const lit = (current: Cue) => {
      const { container, unmount } = render(ReadDrillSteps, {
        props: {
          drill: { ...withExample, start: own, steps: [learners] },
          controller: controller(current),
        },
      });
      const classes = [...container.querySelectorAll(".steps li.current")].map((li) =>
        li.querySelector(".cue")!.textContent!.trim(),
      );
      unmount();
      return classes;
    };
    expect(lit(own)).toEqual(["Start from"]);
    expect(lit(learners.prompt)).toEqual(["sila"]);
  });

  it("has no play button without a player, and no row without the sentence", () => {
    const shown = render(ReadDrillSteps, {
      props: { drill: { ...withExample, start }, controller: null },
    });
    expect(shown.container.querySelector(".start .play")).toBeNull();
    shown.unmount();
    const { container } = render(ReadDrillSteps, {
      props: { drill: withExample, controller: null },
    });
    expect(container.querySelector(".start")).toBeNull();
  });
});

describe("ReadDrillSteps", () => {
  it("writes out the instruction, the model and every step", () => {
    const { getByText } = render(ReadDrillSteps, { props: { drill, controller: null } });
    expect(getByText("Change the sentence.")).toBeTruthy();
    expect(getByText("Nia siya dinhi.")).toBeTruthy();
    expect(getByText("si Huwan")).toBeTruthy();
    expect(getByText("sila")).toBeTruthy();
  });

  it("writes a Cebuano instruction as said, the hint under it, the English for a long-press", () => {
    const said = {
      ...cue(1, "narrator", "Gamita ang bag-ong pulong.", 0),
      english: "Say it with the new word.",
    };
    const note = "A short word like ko goes right after dili.";
    const { container } = render(ReadDrillSteps, {
      props: { drill: { ...drill, opener: said, note }, controller: null },
    });
    expect(container.querySelector(".instruction")!.textContent).toBe("Gamita ang bag-ong pulong.");
    expect(container.querySelector(".hint")!.textContent).toBe(note);
    expect(englishFor("Gamita ang bag-ong pulong.")).toBe("Say it with the new word.");
  });

  it("has no hint line for a drill with no hint", () => {
    const { container } = render(ReadDrillSteps, { props: { drill, controller: null } });
    expect(container.querySelector(".hint")).toBeNull();
  });

  it("offers no ▶ without a player", () => {
    const { queryByRole } = render(ReadDrillSteps, { props: { drill, controller: null } });
    expect(queryByRole("button", { name: "Play this step" })).toBeNull();
    expect(queryByRole("button", { name: "Play the model sentence" })).toBeNull();
  });

  it("plays each line from its own cue: the model, not the instruction that shares its ref", async () => {
    const ctrl = controller();
    const { getAllByRole, getByRole } = render(ReadDrillSteps, {
      props: { drill, controller: ctrl },
    });
    const [first, second] = getAllByRole("button", { name: "Play this step" });
    await fireEvent.click(first);
    expect(ctrl.playCue).toHaveBeenLastCalledWith("affix_drill", p1);
    await fireEvent.click(second);
    expect(ctrl.playCue).toHaveBeenLastCalledWith("affix_drill", p2);
    await fireEvent.click(getByRole("button", { name: "Play the model sentence" }));
    expect(ctrl.playCue).toHaveBeenLastCalledWith("affix_drill", model);
    expect(ctrl.playRef).not.toHaveBeenCalled();
  });

  it("forgets the answers shown once another lesson's drill is drawn in the same place", async () => {
    const view = render(ReadDrillSteps, { props: { drill, controller: null } });
    await fireEvent.click(view.getByRole("button", { name: "Show the answer" }));
    expect(view.queryByRole("button", { name: "Show the answer" })).toBeNull();
    // The pager reuses the component: the next practice lesson's drill, same cue indices.
    const next = { ...drill, steps: [...drill.steps] };
    await view.rerender({ drill: next, controller: null });
    expect(view.getByRole("button", { name: "Show the answer" })).toBeTruthy();
    // ...while the same drill drawn again keeps what was shown on it.
    await fireEvent.click(view.getByRole("button", { name: "Show the answer" }));
    await view.rerender({ drill: next, controller: null });
    expect(view.queryByRole("button", { name: "Show the answer" })).toBeNull();
  });

  it("blurs each answer while captions are blurred, until it is tapped", async () => {
    const { getByRole, queryByRole, getByText } = render(ReadDrillSteps, {
      props: { drill, controller: null },
    });
    await fireEvent.click(getByRole("button", { name: "Show the answer" }));
    expect(queryByRole("button", { name: "Show the answer" })).toBeNull();
    expect(getByText("Nia si Huwan dinhi.").tagName).toBe("SPAN");
  });

  it("shows the answers plainly with captions on", () => {
    captionBlurPref.set(false);
    const { queryByRole, getByText } = render(ReadDrillSteps, {
      props: { drill, controller: null },
    });
    expect(queryByRole("button", { name: "Show the answer" })).toBeNull();
    expect(getByText("Nia si Huwan dinhi.")).toBeTruthy();
  });

  it("marks the step playing now, and none while another recording plays", () => {
    const playing = render(ReadDrillSteps, { props: { drill, controller: controller(a1) } });
    expect(playing.container.querySelector("li.current")?.textContent).toContain("si Huwan");
    playing.unmount();

    const elsewhere = render(ReadDrillSteps, {
      props: { drill, controller: controller({ ...a1, section_type: "natural_speed" }) },
    });
    expect(elsewhere.container.querySelector("li.current")).toBeNull();
    elsewhere.unmount();

    const narration = render(ReadDrillSteps, {
      props: { drill, controller: controller({ ...a1, ref: null }) },
    });
    expect(narration.container.querySelector("li.current")).toBeNull();
  });

  it("leaves out the model line for a drill that has none", () => {
    const { queryByText } = render(ReadDrillSteps, {
      props: { drill: { ...drill, model: null, label: opener.text }, controller: null },
    });
    expect(queryByText("Model")).toBeNull();
  });

  it("shows the written spelling where the lesson has one, and plays the same cue", async () => {
    const ctrl = controller();
    const written: StoryDrill = {
      ...drill,
      model: { ...model, written: "Nîa siyá dínhi." },
      steps: [
        { prompt: { ...p1, written: "si Juan" }, answer: { ...a1, written: "Nîa si Juan dínhi." } },
        drill.steps[1],
      ],
    };
    captionBlurPref.set(false);
    const { container } = render(ReadDrillSteps, { props: { drill: written, controller: ctrl } });
    const texts = [...container.querySelectorAll(".model .ceb, .cue, .answer")].map(
      (e) => e.textContent,
    );
    expect(texts).toEqual(["Nîa siyá dínhi.", "si Juan", "Nîa si Juan dínhi.", "sila"]);
    captionBlurPref.set(true);
    const blurred = render(ReadDrillSteps, { props: { drill: written, controller: ctrl } });
    expect(blurred.container.querySelector(".answer.blurred")!.textContent).toBe(
      "Nîa si Juan dínhi.",
    );
  });
});
