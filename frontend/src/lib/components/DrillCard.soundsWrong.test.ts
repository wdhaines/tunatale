/**
 * "Sounds wrong?" is NOT on the Review card (tunatale-d4h5, owner 2026-12-04:
 * "Move sounds wrong into card details"). It lives in the Cards page's row menu,
 * which the Review card's "Card details" link opens; see
 * routes/cards/page.soundsWrong.test.ts.
 */
import { describe, it, expect, vi } from "vitest";
import { render, fireEvent } from "@testing-library/svelte";
import { makeSRSItemDetail } from "../../test/factories";
import DrillCard from "./DrillCard.svelte";

const onRate = vi.fn().mockResolvedValue(undefined);

describe("DrillCard: no Sounds wrong? on the card", () => {
  for (const direction of ["production", "recognition"] as const) {
    it(`a ${direction} word card with audio has no report button, front or back`, async () => {
      const item = makeSRSItemDetail({
        id: 7,
        text: "hus",
        translation: "house",
        card_type: "vocab",
        audio_url: "/api/srs/media/tts_hus_old.mp3",
        audio_source: "tts",
      });
      const r = render(DrillCard, { item, direction, onRate });
      expect(r.queryByRole("button", { name: "Sounds wrong?" })).toBeNull();
      await fireEvent.click(r.getByRole("button", { name: "Show" }));
      // Control: the back is showing (the play button is there) and still no report button.
      expect(r.container.querySelector(".drill-card audio")).toBeTruthy();
      expect(r.queryByRole("button", { name: "Sounds wrong?" })).toBeNull();
    });
  }
});
