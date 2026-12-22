/** The sentence band editor (tunatale-fau0.7): pick or type a line, see the front, save or remove it. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, waitFor } from "@testing-library/svelte";
import { makeSRSItemDetail } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: {
    getPictureBand: vi.fn(),
    adaptPictureBand: vi.fn(),
    previewPictureBand: vi.fn(),
    setPictureBand: vi.fn(),
    removePictureBand: vi.fn(),
  },
}));

import { api, type ImageItemResponse } from "#lib/api.js";
import PictureBand from "./PictureBand.svelte";

const mocked = vi.mocked(api);
const LINE = "Vi har en ___ for dette.";
const SUGGESTION = { line: LINE, english: "We have an arrangement for this." };
const saved = {} as ImageItemResponse;

function open() {
  const onsaved = vi.fn();
  const item = makeSRSItemDetail({ id: 5, language_code: "no", image_url: "/api/srs/media/a.jpg" });
  return { onsaved, ...render(PictureBand, { props: { item, onsaved } }) };
}

const input = (r: ReturnType<typeof open>) =>
  r.getByLabelText("Line under the picture") as HTMLInputElement;
const type = (r: ReturnType<typeof open>, value: string) =>
  fireEvent.input(input(r), { target: { value } });
const button = (r: ReturnType<typeof open>, name: string) =>
  r.getByRole("button", { name }) as HTMLButtonElement;

beforeEach(() => {
  vi.resetAllMocks();
  mocked.getPictureBand.mockResolvedValue({
    line: null,
    suggestions: [SUGGESTION],
    adaptable: true,
  });
  mocked.previewPictureBand.mockResolvedValue({ svg: "<svg>#1</svg>", problem: null });
  mocked.setPictureBand.mockResolvedValue(saved);
  mocked.removePictureBand.mockResolvedValue(saved);
});

describe("PictureBand", () => {
  it("previews a picked example as the server draws it, and saves it", async () => {
    const r = open();
    await fireEvent.click(await r.findByText(LINE));
    const img = await r.findByAltText("The card front with this line");
    expect(img.getAttribute("src")).toBe(
      `data:image/svg+xml;charset=utf-8,${encodeURIComponent("<svg>#1</svg>")}`,
    );
    expect(mocked.previewPictureBand).toHaveBeenCalledWith(5, LINE);
    await fireEvent.click(button(r, "Save line"));
    expect(mocked.setPictureBand).toHaveBeenCalledWith(5, LINE);
    await waitFor(() => expect(r.onsaved).toHaveBeenCalledOnce());
  });

  it("says what is wrong with a typed line and does not let it be saved", async () => {
    mocked.previewPictureBand.mockResolvedValue({ svg: null, problem: "exactly one ___" });
    const r = open();
    await type(r, "Uten hull.");
    expect(await r.findByText("exactly one ___")).toBeTruthy();
    expect(button(r, "Save line").disabled).toBe(true);
  });

  it("draws only the last line typed", async () => {
    const answers: ((p: { svg: string; problem: null }) => void)[] = [];
    mocked.previewPictureBand.mockImplementation(
      () => new Promise((resolve) => answers.push(resolve)),
    );
    const r = open();
    await type(r, "En ___.");
    await type(r, "En ny ___.");
    await waitFor(() => expect(answers).toHaveLength(1));
    expect(mocked.previewPictureBand).toHaveBeenLastCalledWith(5, "En ny ___.");
    await type(r, "Et ___.");
    await waitFor(() => expect(answers).toHaveLength(2));
    answers[1]({ svg: "new", problem: null });
    const img = await r.findByAltText("The card front with this line");
    answers[0]({ svg: "old", problem: null });
    await Promise.resolve();
    expect(img.getAttribute("src")).toContain("new");
  });

  it("clears the preview with the line, and asks nothing for an empty one", async () => {
    const r = open();
    await fireEvent.click(await r.findByText(LINE));
    await r.findByAltText("The card front with this line");
    await type(r, " ");
    expect(r.queryByAltText("The card front with this line")).toBeNull();
    expect(mocked.previewPictureBand).toHaveBeenCalledOnce();
  });

  it("shows the line a card has and takes it off", async () => {
    mocked.getPictureBand.mockResolvedValue({ line: LINE, suggestions: [], adaptable: false });
    const r = open();
    await waitFor(() => expect(input(r).value).toBe(LINE));
    expect(r.queryByText("Shorten the dictionary examples")).toBeNull();
    await fireEvent.click(button(r, "Remove line"));
    expect(mocked.removePictureBand).toHaveBeenCalledWith(5);
    await waitFor(() => expect(r.onsaved).toHaveBeenCalledOnce());
  });

  it("keeps a line typed before the card's own line arrives", async () => {
    let answer: (b: { line: string; suggestions: never[]; adaptable: boolean }) => void = () => {};
    mocked.getPictureBand.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    const r = open();
    await type(r, "En dristig ___.");
    answer({ line: LINE, suggestions: [], adaptable: false });
    // The rest of the answer is used: this card has a line to remove.
    await waitFor(() => expect(button(r, "Remove line")).toBeTruthy());
    expect(input(r).value).toBe("En dristig ___.");
  });

  it("drops an old failure once the line changes", async () => {
    mocked.previewPictureBand.mockRejectedValueOnce(new Error("Failed to fetch"));
    const r = open();
    await type(r, "En ___.");
    await r.findByRole("alert");
    await type(r, "En ny ___.");
    expect(r.queryByRole("alert")).toBeNull();
    expect(await r.findByAltText("The card front with this line")).toBeTruthy();
  });

  it("adds the shortened examples to the list, each line once", async () => {
    mocked.adaptPictureBand.mockResolvedValue({
      suggestions: [SUGGESTION, { line: "En ny ___.", english: "A new system." }],
    });
    const r = open();
    await fireEvent.click(await r.findByText("Shorten the dictionary examples"));
    expect(await r.findByText("En ny ___.")).toBeTruthy();
    expect(r.getAllByText(LINE)).toHaveLength(1);
    // Only the new line is marked as the model's.
    expect(r.getAllByText(/Reworded by the model/)).toHaveLength(1);
    expect(r.queryByText(/No example could be shortened/)).toBeNull();
  });

  it("says so when no example could be shortened", async () => {
    mocked.adaptPictureBand.mockResolvedValue({ suggestions: [] });
    const r = open();
    await fireEvent.click(await r.findByText("Shorten the dictionary examples"));
    expect(await r.findByText(/No example could be shortened/)).toBeTruthy();
  });

  it.each([
    ["loading", () => mocked.getPictureBand.mockRejectedValue(new Error("boom")), null],
    ["preview", () => mocked.previewPictureBand.mockRejectedValue("boom"), "type"],
    ["adapting", () => mocked.adaptPictureBand.mockRejectedValue(new Error("boom")), "adapt"],
    ["saving", () => mocked.setPictureBand.mockRejectedValue(new Error("boom")), "save"],
  ])("shows a failure while %s", async (_name, fail, action) => {
    fail();
    const r = open();
    if (action === "type") await type(r, "En ___.");
    if (action === "adapt")
      await fireEvent.click(await r.findByText("Shorten the dictionary examples"));
    if (action === "save") {
      await fireEvent.click(await r.findByText(LINE));
      await r.findByAltText("The card front with this line");
      await fireEvent.click(button(r, "Save line"));
    }
    expect((await r.findByRole("alert")).textContent).toBe("boom");
    expect(r.onsaved).not.toHaveBeenCalled();
  });

  it("drops a failed preview of a line since changed", async () => {
    const rejects: ((e: Error) => void)[] = [];
    mocked.previewPictureBand.mockImplementationOnce(
      () => new Promise((_resolve, reject) => rejects.push(reject)),
    );
    const r = open();
    await type(r, "En ___.");
    await waitFor(() => expect(rejects).toHaveLength(1));
    await type(r, "En ny ___.");
    rejects[0](new Error("old"));
    await r.findByAltText("The card front with this line");
    expect(r.queryByRole("alert")).toBeNull();
  });
});
