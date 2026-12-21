import { describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/svelte";

const nav = vi.hoisted(() => ({ navigating: { to: null as object | null } }));
vi.mock("$app/state", () => nav);

import NavProgress from "./NavProgress.svelte";

describe("NavProgress", () => {
  it("shows only while a page is on its way", () => {
    expect(render(NavProgress).container.querySelector(".nav-progress")).toBeNull();
    nav.navigating.to = {};
    expect(render(NavProgress).container.querySelector(".nav-progress")).toBeTruthy();
  });
});
