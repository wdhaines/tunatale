import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, waitFor } from "@testing-library/svelte";
import LoadError from "./LoadError.svelte";

describe("LoadError", () => {
  it("says what failed; Retry asks once, busy until it answers", async () => {
    let done!: () => void;
    const onretry = vi.fn(() => new Promise<void>((r) => (done = r)));
    const { getByRole } = render(LoadError, { props: { message: "No luck.", onretry } });
    expect(getByRole("alert").textContent).toContain("No luck.");
    const button = getByRole("button", { name: "Retry" }) as HTMLButtonElement;
    await fireEvent.click(button);
    expect(button.disabled).toBe(true);
    button.click(); // a real click: a disabled button takes none
    expect(onretry).toHaveBeenCalledOnce();
    done();
    await waitFor(() => expect(button.disabled).toBe(false));
  });
});
