import { describe, expect, it } from "vitest";
import { render } from "@testing-library/svelte";
import Skeleton from "./Skeleton.svelte";

describe("Skeleton", () => {
  it("has the size it is given and says nothing", () => {
    const { container } = render(Skeleton, {
      props: { width: "4rem", height: "2em", round: true },
    });
    const sk = container.querySelector<HTMLElement>(".sk")!;
    expect(sk.style.width).toBe("4rem");
    expect(sk.style.height).toBe("2em");
    expect(sk.classList.contains("round")).toBe(true);
    expect(sk.getAttribute("aria-hidden")).toBe("true");
    expect(sk.textContent!.trim()).toBe("");
  });
});
