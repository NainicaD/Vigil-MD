import { describe, expect, it } from "vitest";
import { resultsHeading } from "./format";

describe("resultsHeading", () => {
  it("says how many of the top matches are of each kind", () => {
    expect(resultsHeading("device", 6)).toBe("Top 6 devices found");
    expect(resultsHeading("manufacturer", 4)).toBe("Top 4 companies found");
    expect(resultsHeading("product_code", 10)).toBe("Top 10 product codes found");
  });

  it("reads naturally for one", () => {
    expect(resultsHeading("device", 1)).toBe("1 device found");
    expect(resultsHeading("manufacturer", 1)).toBe("1 company found");
    expect(resultsHeading("product_code", 1)).toBe("1 product code found");
  });
});
