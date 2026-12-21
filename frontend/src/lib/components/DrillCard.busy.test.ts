// A grade can take seconds on the box (a garbage-collection stop, tunatale-xnv9.8), and the
// owner tapped again not knowing it had landed (2026-12-21). The second tap was already
// swallowed; these pin that the buttons now SAY they are busy, and come back after.
import { describe, it, expect, vi } from "vitest";
import { render, fireEvent } from "@testing-library/svelte";
import { tick } from "svelte";
import DrillCard from "./DrillCard.svelte";
import { makeSRSItemDetail } from "../../test/factories";

const item = makeSRSItemDetail({ text: "virksomhet", translation: "business" });

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((r) => (resolve = r));
  return { promise, resolve };
}

async function revealed(onRate: (rating: string, timeMs: number) => Promise<void>) {
  const view = render(DrillCard, { item, direction: "recognition", onRate });
  await fireEvent.click(await view.findByRole("button", { name: "Show" }));
  return view;
}

function gradeButtons(container: HTMLElement): HTMLButtonElement[] {
  return [...container.querySelectorAll<HTMLButtonElement>(".grade-btn")];
}

describe("DrillCard while a grade is in flight", () => {
  it("marks the tapped button busy and disables all four until the grade lands", async () => {
    const pending = deferred();
    const onRate = vi.fn<(rating: string, timeMs: number) => Promise<void>>(() => pending.promise);
    const { container, getByRole } = await revealed(onRate);

    await fireEvent.click(getByRole("button", { name: "Good" }));

    const buttons = gradeButtons(container);
    expect(buttons).toHaveLength(4);
    expect(buttons.every((b) => b.disabled)).toBe(true);
    const busy = buttons.filter((b) => b.getAttribute("aria-busy") === "true");
    expect(busy.map((b) => b.textContent?.trim())).toEqual(["Good"]);
    expect(busy[0].querySelector(".grade-spinner")).not.toBeNull();

    pending.resolve();
    await pending.promise;
    await tick();
    const after = gradeButtons(container);
    expect(after.some((b) => b.disabled)).toBe(false);
    expect(after.some((b) => b.getAttribute("aria-busy") === "true")).toBe(false);
    expect(container.querySelector(".grade-spinner")).toBeNull();
  });

  it("a second tap while busy grades nothing more", async () => {
    const pending = deferred();
    const onRate = vi.fn<(rating: string, timeMs: number) => Promise<void>>(() => pending.promise);
    const { getByRole } = await revealed(onRate);

    await fireEvent.click(getByRole("button", { name: "Good" }));
    await fireEvent.click(getByRole("button", { name: "Again" }));

    expect(onRate).toHaveBeenCalledTimes(1);
    expect(onRate.mock.calls[0][0]).toBe("good");
    pending.resolve();
  });
});
