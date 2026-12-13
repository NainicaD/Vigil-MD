import { describe, expect, it } from "vitest";
import { decisionLabel, fdaUrl } from "./premarket";

describe("premarket helpers", () => {
  it("spells out only the decision codes FDA documents", () => {
    expect(decisionLabel("APPR")).toBe("Approved (APPR)");
    expect(decisionLabel("APWD")).toBe("Withdrawn after approval (APWD)");
    expect(decisionLabel("OK30")).toBe("OK30"); // not in FDA's field list: shown as written
    expect(decisionLabel(null)).toBe("");
  });

  it("links each kind to its FDA database page", () => {
    const base = "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs";
    expect(fdaUrl("pma", "P970003", "S002")).toBe(`${base}/cfpma/pma.cfm?id=P970003S002`);
    expect(fdaUrl("510k", "K213456")).toBe(`${base}/cfpmn/pmn.cfm?ID=K213456`);
    expect(fdaUrl("de_novo", "DEN200001")).toBe(`${base}/cfpmn/denovo.cfm?ID=DEN200001`);
    expect(fdaUrl("hde", "H020007")).toBe(`${base}/cfhde/hde.cfm?id=H020007`);
    expect(fdaUrl("other", "BK123")).toBeNull();
  });
});
