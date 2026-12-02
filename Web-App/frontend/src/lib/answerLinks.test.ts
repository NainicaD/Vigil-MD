import { describe, expect, it } from "vitest";
import type { RankingData, RankingRow } from "../api/types";
import { finderPath, rankingRowPath } from "./answerLinks";

const row = (kind: string, entity_id: string | null): RankingRow =>
  ({ kind, entity_id, title: "t", subtitle: null, value: 1, unit: "recalls" }) as RankingRow;
const ranking = (metric: string, finder: RankingData["finder"]): RankingData =>
  ({ target: "device", metric, heading: null, finder, rows: [] }) as RankingData;

describe("finderPath", () => {
  it("keeps only the finder's own parameters, in its order", () => {
    expect(finderPath({ year_from: 2022, class: "I", evil: "x", category: "software" })).toBe(
      "/recalls?category=software&class=I&year_from=2022",
    );
    expect(finderPath({})).toBe("/recalls");
  });

  it("encodes values", () => {
    expect(finderPath({ manufacturer: "medtronic minimed & co" })).toBe("/recalls?manufacturer=medtronic+minimed+%26+co");
  });
});

describe("rankingRowPath", () => {
  it("links devices, companies and product codes to their pages", () => {
    const r = ranking("deaths", null);
    expect(rankingRowPath(row("device", "dev:a1"), r)).toBe("/device/device/dev%3Aa1");
    expect(rankingRowPath(row("manufacturer", "medtronic minimed"), r)).toBe("/device/manufacturer/medtronic%20minimed");
    expect(rankingRowPath(row("product_code", "LZG"), r)).toBe("/device/product_code/LZG");
  });

  it("opens the recall finder for a year or a recall firm, with the ranking's filters", () => {
    const r = ranking("recalls", { class: "I", year_from: 2022 });
    expect(rankingRowPath(row("year", "2024"), r)).toBe("/recalls?class=I&year_from=2024&year_to=2024");
    expect(rankingRowPath(row("manufacturer", "teleflex"), r)).toBe("/recalls?class=I&year_from=2022&manufacturer=teleflex");
    expect(rankingRowPath(row("device", "dev:a1"), r)).toBe("/device/device/dev%3Aa1");     // a device page
  });

  it("gives no link where no page shows the same thing", () => {
    expect(rankingRowPath(row("company", "medtronic minimed"), ranking("deaths", null))).toBeNull();
    expect(rankingRowPath(row("year", "2024"), ranking("recalls", null))).toBeNull();          // finder cannot
    expect(rankingRowPath(row("manufacturer", "x"), ranking("recalls", null))).toBeNull();
    expect(rankingRowPath(row("year", "20x4"), ranking("recalls", {}))).toBeNull();
    expect(rankingRowPath(row("device", null), ranking("deaths", null))).toBeNull();
    expect(rankingRowPath(row("javascript:alert(1)", "x"), ranking("deaths", null))).toBeNull();
  });
});
