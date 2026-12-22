import { describe, expect, it } from "vitest";
import { chartHref, chartPlace } from "./verbChartLink.js";

describe("chartHref", () => {
  it("names the row and each affix to mark", () => {
    expect(chartHref({ row: "agent-mo", affixes: ["mo-", "mi-"] })).toBe(
      "/reference/verb-chart?row=agent-mo&affix=mo-&affix=mi-",
    );
  });

  it("reads back through URLSearchParams, the way the chart page reads it", () => {
    const href = chartHref({ row: "circumstance-an", affixes: ["gi-…-an"] });
    const params = new URL(href, "http://x").searchParams;
    expect([params.get("row"), params.getAll("affix")]).toEqual(["circumstance-an", ["gi-…-an"]]);
  });
});

describe("chartPlace", () => {
  it("reads back what chartHref writes, and the backend's spelling of the same address", () => {
    const place = { row: "circumstance-an", affixes: ["-an", "gi-…-an"] };
    expect(chartPlace(chartHref(place))).toEqual(place);
    // backend ceb/chart_links.py::href (tests/test_ceb_chart_links.py)
    expect(
      chartPlace("/reference/verb-chart?row=circumstance-an&affix=-an&affix=gi-%E2%80%A6-an"),
    ).toEqual(place);
  });

  it("is null for the whole chart and for any other page", () => {
    for (const href of [
      "/reference/verb-chart",
      "/reference/verb-chart?affix=mo-",
      "/review?row=x",
      "#row",
    ]) {
      expect(chartPlace(href), href).toBeNull();
    }
  });
});
