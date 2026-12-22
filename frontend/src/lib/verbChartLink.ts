/**
 * The address that opens the verb chart at a form (tunatale-h0q3.47): its row, with the
 * affixes to mark in it. The backend writes the same address into a card's verb forms
 * (`ceb/chart_links.py::href`), so the chart page reads one shape from both.
 */
export interface ChartPlace {
  row: string;
  affixes: string[];
}

export function chartHref(place: ChartPlace): string {
  const params = new URLSearchParams({ row: place.row });
  for (const a of place.affixes) params.append("affix", a);
  return `/reference/verb-chart?${params.toString()}`;
}

/** The place *href* opens the chart at; null for any other link, and for the chart with no row named. */
export function chartPlace(href: string): ChartPlace | null {
  const [path, query] = href.split("?");
  const params = new URLSearchParams(query);
  const row = params.get("row");
  if (path !== "/reference/verb-chart" || row === null) return null;
  return { row, affixes: params.getAll("affix") };
}
