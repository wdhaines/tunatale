/**
 * The Review card's "Sounds wrong?" sheet (tunatale-n4hj). Owner decisions 2026-12-04:
 * tap the wrong letter + what happened + what I heard (all optional), draw a new take,
 * hear old against new, keep one. A Forvo recording offers another speaker or the app's voice.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor } from "@testing-library/svelte";
import { makeSRSItemDetail } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: { reportAudio: vi.fn(), drawAudioTake: vi.fn(), decideAudioTake: vi.fn() },
}));

import { api } from "#lib/api.js";
import SoundsWrongSheet from "./SoundsWrongSheet.svelte";

const report = vi.mocked(api.reportAudio);
const draw = vi.mocked(api.drawAudioTake);
const decide = vi.mocked(api.decideAudioTake);

function sheet(overrides = {}, onclose = vi.fn(), onkept = vi.fn()) {
  const item = makeSRSItemDetail({
    id: 7,
    text: "hus",
    card_type: "vocab",
    audio_url: "/api/srs/media/tts_hus_old.mp3",
    audio_source: "tts",
    ...overrides,
  });
  return { ...render(SoundsWrongSheet, { props: { item, onclose, onkept } }), onclose, onkept };
}

function refusal(status: number, detail: string) {
  return Object.assign(new Error(detail), { status, detail });
}

describe("SoundsWrongSheet", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    report.mockResolvedValue(41);
    draw.mockResolvedValue({
      candidate_url: "/api/srs/media/tts_hus_new.mp3",
      candidate_source: "tts",
    });
    decide.mockResolvedValue({ audio_url: "/api/srs/media/tts_hus_new.mp3", audio_source: "tts" });
  });

  it("sends the tapped letters, the labels and what was heard, then draws the app's voice", async () => {
    const { getByRole, getByLabelText } = sheet();
    await fireEvent.click(getByRole("button", { name: "Letter 2: u" }));
    await fireEvent.click(getByRole("button", { name: "Wrong stress" }));
    await fireEvent.click(getByRole("button", { name: "Said twice" }));
    await fireEvent.click(getByRole("button", { name: "Said twice" })); // untapped again
    await fireEvent.input(getByLabelText("What I heard (optional)"), { target: { value: "hós" } });
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => expect(draw).toHaveBeenCalledWith(41, "tts"));
    expect(report).toHaveBeenCalledWith(7, { letters: [1], what: ["stress"], heard: "hós" }, null);
  });

  it("marks a tapped letter and label as pressed", async () => {
    const { getByRole } = sheet();
    const letter = getByRole("button", { name: "Letter 1: h" });
    expect(letter.getAttribute("aria-pressed")).toBe("false");
    await fireEvent.click(letter);
    expect(letter.getAttribute("aria-pressed")).toBe("true");
  });

  it("offers the voice's labels for a TTS take and a recording's for Forvo", () => {
    const voice = sheet();
    expect(voice.queryByRole("button", { name: "Sounds English" })).toBeTruthy();
    expect(voice.queryByRole("button", { name: "Bad recording" })).toBeNull();
    voice.unmount();
    const forvo = sheet({ audio_source: "forvo" });
    expect(forvo.queryByRole("button", { name: "Bad recording" })).toBeTruthy();
    expect(forvo.queryByRole("button", { name: "Sounds English" })).toBeNull();
    expect(forvo.queryByRole("button", { name: "Get a new take" })).toBeNull();
  });

  it("keep new puts the new take on the card and closes", async () => {
    const { getByRole, onkept, onclose } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => getByRole("button", { name: "Keep new" }));
    await fireEvent.click(getByRole("button", { name: "Keep new" }));
    await waitFor(() => expect(onkept).toHaveBeenCalledWith("/api/srs/media/tts_hus_new.mp3"));
    expect(decide).toHaveBeenCalledWith(41, "keep_new");
    expect(onclose).toHaveBeenCalled();
  });

  it("the result plays both takes", async () => {
    const { getByRole, container } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => getByRole("button", { name: "Play the new take" }));
    const srcs = [...container.querySelectorAll("audio")].map((a) => a.getAttribute("src"));
    expect(srcs).toEqual(["/api/srs/media/tts_hus_new.mp3", "/api/srs/media/tts_hus_old.mp3"]);
    expect(getByRole("button", { name: "Play the old take" })).toBeTruthy();
  });

  it("keep the old one changes nothing on the card", async () => {
    const { getByRole, onkept, onclose } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => getByRole("button", { name: "Keep the old one" }));
    await fireEvent.click(getByRole("button", { name: "Keep the old one" }));
    await waitFor(() => expect(onclose).toHaveBeenCalled());
    expect(decide).toHaveBeenCalledWith(41, "keep_old");
    expect(onkept).not.toHaveBeenCalled();
  });

  it("still wrong, again labels the rejected take and draws once more", async () => {
    const { getByRole } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => getByRole("button", { name: "Still wrong, again" }));
    report.mockResolvedValue(42);
    await fireEvent.click(getByRole("button", { name: "Still wrong, again" }));
    await waitFor(() => getByRole("button", { name: "Get a new take" }));
    expect(decide).toHaveBeenCalledWith(41, "again");
    await fireEvent.click(getByRole("button", { name: "Wrong sound" }));
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => expect(draw).toHaveBeenLastCalledWith(42, "tts"));
    expect(report).toHaveBeenLastCalledWith(7, { letters: [], what: ["sound"], heard: "" }, 41);
  });

  it("no other Forvo speaker offers the app's voice on the same report", async () => {
    draw.mockRejectedValueOnce(refusal(409, "no_other_speaker"));
    const { getByRole, getByText } = sheet({ audio_source: "forvo" });
    await fireEvent.click(getByRole("button", { name: "Another speaker" }));
    await waitFor(() => getByText("Forvo has no other speaker for this word."));
    await fireEvent.click(getByRole("button", { name: "App's voice" }));
    await waitFor(() => expect(draw).toHaveBeenLastCalledWith(41, "tts"));
    expect(report).toHaveBeenCalledTimes(1);
  });

  it("a failed draw says why and can be closed", async () => {
    draw.mockRejectedValueOnce(refusal(502, "The voice returned no take"));
    const { getByRole, getByText, onclose } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => getByText("No new take: The voice returned no take"));
    await fireEvent.click(getByRole("button", { name: "Close" }));
    expect(onclose).toHaveBeenCalled();
  });

  it("shows the drawing state while the take is checked", async () => {
    let finish: (v: { candidate_url: string; candidate_source: string }) => void = () => {};
    draw.mockReturnValueOnce(new Promise((r) => (finish = r)));
    const { getByRole, getByText } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => getByText("Drawing and checking a new take…"));
    finish({ candidate_url: "/api/srs/media/x.mp3", candidate_source: "tts" });
    await waitFor(() => getByRole("button", { name: "Keep new" }));
  });

  it("letters go in word order whatever order they were tapped", async () => {
    const { getByRole } = sheet();
    await fireEvent.click(getByRole("button", { name: "Letter 3: s" }));
    await fireEvent.click(getByRole("button", { name: "Letter 1: h" }));
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => expect(report).toHaveBeenCalled());
    expect(report.mock.calls[0][1].letters).toEqual([0, 2]);
  });

  it("a recording can go straight to the app's voice", async () => {
    const { getByRole } = sheet({ audio_source: "forvo" });
    await fireEvent.click(getByRole("button", { name: "App's voice" }));
    await waitFor(() => expect(draw).toHaveBeenCalledWith(41, "tts"));
  });

  it("another speaker's take says where it came from, and both takes play", async () => {
    draw.mockResolvedValueOnce({
      candidate_url: "/api/srs/media/no_hus_2.mp3",
      candidate_source: "forvo",
    });
    // A refused play (no user gesture yet, a missing file) is swallowed, never thrown at the learner.
    const play = vi
      .spyOn(HTMLMediaElement.prototype, "play")
      .mockRejectedValue(new Error("NotAllowedError"));
    const { getByRole, getByText } = sheet({ audio_source: "forvo" });
    await fireEvent.click(getByRole("button", { name: "Another speaker" }));
    await waitFor(() => getByText("Another Forvo speaker"));
    await fireEvent.click(getByRole("button", { name: "Play the new take" }));
    await fireEvent.click(getByRole("button", { name: "Play the old take" }));
    expect(play).toHaveBeenCalledTimes(2);
    play.mockRestore();
  });

  it("a failed report says why and draws nothing", async () => {
    report.mockRejectedValueOnce(new Error("POST /api/srs/items/7/audio-reports: Item not found"));
    const { getByRole, getByText } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() =>
      getByText("No new take: POST /api/srs/items/7/audio-reports: Item not found"),
    );
    expect(draw).not.toHaveBeenCalled();
  });

  it("a draw refused with no detail says the error's message", async () => {
    draw.mockRejectedValueOnce(new Error("network down"));
    const { getByRole, getByText } = sheet();
    await fireEvent.click(getByRole("button", { name: "Get a new take" }));
    await waitFor(() => getByText("No new take: network down"));
  });

  it("no other speaker can also just close", async () => {
    draw.mockRejectedValueOnce(refusal(409, "no_other_speaker"));
    const { getByRole, getByText, onclose } = sheet({ audio_source: "forvo" });
    await fireEvent.click(getByRole("button", { name: "Another speaker" }));
    await waitFor(() => getByText("Forvo has no other speaker for this word."));
    await fireEvent.click(getByRole("button", { name: "Close" }));
    expect(onclose).toHaveBeenCalled();
  });

  it("tapping outside the sheet closes it", async () => {
    const { container, onclose } = sheet();
    await fireEvent.click(container.querySelector(".scrim") as Element);
    expect(onclose).toHaveBeenCalled();
  });

  it("cancel closes without a report", async () => {
    const { getByRole, onclose } = sheet();
    await fireEvent.click(getByRole("button", { name: "Cancel" }));
    expect(onclose).toHaveBeenCalled();
    expect(report).not.toHaveBeenCalled();
  });
});
