/**
 * ConfirmDialog's own contract: what resolves it, and its focus trap.
 *
 * Its keyboard paths were pinned only through the review page's "Sync it"
 * confirm, which retired with Mark as Listened (tunatale-5i1p.16). The dialog
 * still guards the cards page's deletes and the Read popover's actions.
 */
import { describe, it, expect, afterEach } from "vitest";
import { fireEvent } from "@testing-library/svelte";
import { flushSync, tick } from "svelte";
import { confirmDialog } from "./ConfirmDialog.svelte";

function parts() {
  const overlay = document.querySelector<HTMLElement>('[role="alertdialog"]');
  if (!overlay) throw new Error("dialog not open");
  const [cancel, confirm] = Array.from(overlay.querySelectorAll<HTMLButtonElement>("button"));
  return { overlay, cancel, confirm };
}

async function open(options?: { destructive?: boolean }) {
  const result = confirmDialog("Delete this card?", options);
  flushSync();
  await tick();
  return result;
}

afterEach(() => {
  document.body.innerHTML = "";
});

describe("ConfirmDialog", () => {
  it("shows the message, focuses Cancel, and resolves true on Confirm", async () => {
    const result = open();
    const { overlay, cancel, confirm } = parts();
    expect(overlay.textContent).toContain("Delete this card?");
    expect(document.activeElement).toBe(cancel);
    await fireEvent.click(confirm);
    expect(await result).toBe(true);
    expect(document.querySelector('[role="alertdialog"]')).toBeNull();
  });

  it("resolves false on Cancel, on Escape, and on a click on the backdrop", async () => {
    let result = open();
    await fireEvent.click(parts().cancel);
    expect(await result).toBe(false);

    result = open();
    await fireEvent.keyDown(parts().overlay, { key: "Escape" });
    expect(await result).toBe(false);

    result = open();
    await fireEvent.click(parts().overlay);
    expect(await result).toBe(false);
  });

  it("a click inside the modal does not dismiss it", async () => {
    const result = open();
    const { overlay, confirm } = parts();
    await fireEvent.click(overlay.querySelector("h2")!);
    expect(document.querySelector('[role="alertdialog"]')).not.toBeNull();
    await fireEvent.click(confirm);
    expect(await result).toBe(true);
  });

  it("marks a destructive confirm", async () => {
    const result = open({ destructive: true });
    expect(parts().confirm.classList.contains("destructive")).toBe(true);
    await fireEvent.click(parts().confirm);
    await result;
  });

  it("traps Tab: from the last button to the first, Shift+Tab from the first to the last", async () => {
    const result = open();
    const { overlay, cancel, confirm } = parts();
    confirm.focus();
    await fireEvent.keyDown(overlay, { key: "Tab" });
    expect(document.activeElement).toBe(cancel);
    await fireEvent.keyDown(overlay, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(confirm);
    await fireEvent.click(confirm);
    await result;
  });

  it("Tab between the buttons is left to the browser", async () => {
    const result = open();
    const { overlay, cancel, confirm } = parts();
    cancel.focus();
    await fireEvent.keyDown(overlay, { key: "Tab" });
    expect(document.activeElement).toBe(cancel); // not moved by the trap
    confirm.focus();
    await fireEvent.keyDown(overlay, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(confirm);
    await fireEvent.keyDown(overlay, { key: "a" }); // not Tab, not Escape: ignored
    expect(document.querySelector('[role="alertdialog"]')).not.toBeNull();
    await fireEvent.click(confirm);
    await result;
  });

  it("pulls focus back in when it is outside the dialog", async () => {
    const outside = document.createElement("button");
    document.body.appendChild(outside);
    const result = open();
    const { overlay, cancel, confirm } = parts();
    outside.focus();
    await fireEvent.keyDown(overlay, { key: "Tab" });
    expect(document.activeElement).toBe(cancel);
    outside.focus();
    await fireEvent.keyDown(overlay, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(confirm);
    await fireEvent.click(confirm);
    await result;
  });

  it("Tab does nothing when nothing in the dialog can take focus", async () => {
    const result = open();
    const { overlay, cancel, confirm } = parts();
    cancel.disabled = true;
    confirm.disabled = true;
    overlay.focus();
    await fireEvent.keyDown(overlay, { key: "Tab" });
    expect(document.activeElement).toBe(overlay);
    confirm.disabled = false;
    await fireEvent.click(confirm);
    await result;
  });

  it("gives focus back to what had it before it opened", async () => {
    const opener = document.createElement("button");
    document.body.appendChild(opener);
    opener.focus();
    const result = open();
    expect(document.activeElement).toBe(parts().cancel);
    await fireEvent.click(parts().cancel);
    await result;
    expect(document.activeElement).toBe(opener);
  });
});
