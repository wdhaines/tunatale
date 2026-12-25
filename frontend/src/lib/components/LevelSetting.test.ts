import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, waitFor } from "@testing-library/svelte";

vi.mock("#lib/api.js", () => ({
  LANGUAGE_STORAGE_KEY: "tt-language",
  api: {
    getCefrLevel: vi.fn(),
    setCefrLevel: vi.fn(),
    getUiCatalog: vi.fn().mockRejectedValue(new Error("no catalog")),
  },
}));

import { api, type EffectiveLevel } from "#lib/api.js";
import { languageStore } from "#lib/stores/language.svelte.js";
import LevelSetting from "./LevelSetting.svelte";

const get = vi.mocked(api.getCefrLevel);
const put = vi.mocked(api.setCefrLevel);
const AUTO: EffectiveLevel = { level: "A2", source: "course", label: "Wolff 6" };
const MINE: EffectiveLevel = { level: "B1", source: "override", label: "" };

const pressed = (el: HTMLElement) => el.getAttribute("aria-pressed");

beforeEach(async () => {
  vi.clearAllMocks();
  await languageStore.set("no");
});

describe("LevelSetting", () => {
  it("shows the level and the course lesson it came from, with Auto pressed", async () => {
    get.mockResolvedValue(AUTO);
    const { findByText, getByRole } = render(LevelSetting);
    expect(await findByText("A2 (auto: Wolff 6)")).toBeTruthy();
    expect(pressed(getByRole("button", { name: "Auto" }))).toBe("true");
    expect(pressed(getByRole("button", { name: "A2" }))).toBe("false");
  });

  it("says when the level is the latest plan's", async () => {
    get.mockResolvedValue({ level: "A2", source: "plan", label: "" });
    const { findByText } = render(LevelSetting);
    expect(await findByText("A2 (auto: latest plan)")).toBeTruthy();
  });

  it("names no plan when there is none to follow (tunatale-3qfx)", async () => {
    get.mockResolvedValue({ level: "A2", source: "default", label: "" });
    const { findByText } = render(LevelSetting);
    expect(await findByText("A2 (auto)")).toBeTruthy();
  });

  it("sets a level, and Auto clears it", async () => {
    get.mockResolvedValue(AUTO);
    put.mockResolvedValueOnce(MINE).mockResolvedValueOnce(AUTO);
    const { findByText, getByRole } = render(LevelSetting);
    await findByText("A2 (auto: Wolff 6)");

    await fireEvent.click(getByRole("button", { name: "B1" }));
    expect(await findByText("B1 (your override)")).toBeTruthy();
    expect(put).toHaveBeenLastCalledWith("B1");
    expect(pressed(getByRole("button", { name: "B1" }))).toBe("true");
    expect(pressed(getByRole("button", { name: "Auto" }))).toBe("false");

    await fireEvent.click(getByRole("button", { name: "Auto" }));
    expect(await findByText("A2 (auto: Wolff 6)")).toBeTruthy();
    expect(put).toHaveBeenLastCalledWith(null);
  });

  it("offers nothing to press until the level is known, and says why it is not", async () => {
    get.mockRejectedValue("offline");
    const { findByRole, getByRole, queryByTestId } = render(LevelSetting);
    expect((await findByRole("alert")).textContent).toBe(
      "Couldn't reach the level setting: offline",
    );
    expect((getByRole("button", { name: "Auto" }) as HTMLButtonElement).disabled).toBe(true);
    expect(pressed(getByRole("button", { name: "Auto" }))).toBe("false");
    expect(queryByTestId("level-now")).toBeNull();
  });

  it("a save that fails says so and keeps the level shown", async () => {
    get.mockResolvedValue(AUTO);
    put.mockRejectedValue(new Error("500"));
    const { findByText, findByRole, getByRole } = render(LevelSetting);
    await findByText("A2 (auto: Wolff 6)");
    await fireEvent.click(getByRole("button", { name: "B1" }));
    expect((await findByRole("alert")).textContent).toBe("Couldn't reach the level setting: 500");
    expect(await findByText("A2 (auto: Wolff 6)")).toBeTruthy();
  });

  it("reads the new language's level on a switch, and drops the old one's late answer", async () => {
    let late: (level: EffectiveLevel) => void = () => {};
    let lateError: (reason: unknown) => void = () => {};
    get
      .mockReturnValueOnce(new Promise((resolve) => (late = resolve)))
      .mockReturnValueOnce(new Promise((_, reject) => (lateError = reject)))
      .mockResolvedValueOnce(MINE);
    const { findByText, queryByText, queryByRole } = render(LevelSetting);
    await languageStore.set("sl");
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    await languageStore.set("ceb");
    expect(await findByText("B1 (your override)")).toBeTruthy();
    late(AUTO);
    lateError(new Error("gone"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(queryByText("A2 (auto: Wolff 6)")).toBeNull();
    expect(queryByRole("alert")).toBeNull();
  });

  it("asks nothing before the language is known", async () => {
    await languageStore.set("");
    render(LevelSetting);
    expect(get).not.toHaveBeenCalled();
  });
});
