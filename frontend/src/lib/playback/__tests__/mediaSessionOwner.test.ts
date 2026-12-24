import { describe, expect, it } from "vitest";
import { claimMediaSession, releaseMediaSession } from "../mediaSessionOwner";

describe("who holds the media session", () => {
  it("lets the last to claim it clear it, once, and nobody else", () => {
    const [leaving, arriving] = [Symbol("leaving"), Symbol("arriving")];
    claimMediaSession(leaving);
    claimMediaSession(arriving); // the next page inits before the last one tears down
    expect(releaseMediaSession(leaving)).toBe(false);
    expect(releaseMediaSession(arriving)).toBe(true);
    expect(releaseMediaSession(arriving)).toBe(false);
  });
});
