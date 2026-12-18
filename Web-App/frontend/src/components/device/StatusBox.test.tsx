import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { EntityStatus, RecallStatus } from "../../api/types";
import { FDA_RECALLS_URL, StatusBox } from "./StatusBox";

const NONE: RecallStatus = {
  total: 0, open: 0, completed: 0, terminated: 0,
  open_class: null, open_first: null, open_latest: null,
  past_class: null, past_first: null, past_latest: null,
};
const REPORTS = { total: 1234, deaths: 12, injuries: 0, malfunctions: 1200, first_year: 2016, last_year: 2026 };

function show(status: EntityStatus, kind: "device" | "manufacturer" | "product_code" = "device") {
  render(<StatusBox status={status} kind={kind} />);
  return screen.getByRole("region", { name: "At a glance" });
}

describe("StatusBox", () => {
  it("says first, in plain words, that a recall is still going on, with FDA's class explained", () => {
    const box = show({
      recalls: { ...NONE, total: 3, open: 1, terminated: 2, open_class: "Class II", open_first: "2025-03-14",
        open_latest: "2025-03-14", past_class: "Class I", past_first: "2019-05-02", past_latest: "2021-08-30" },
      reports: REPORTS,
    });
    expect(box).toHaveTextContent("Has this device been recalled?");
    expect(box).toHaveTextContent("Yes, and 1 recall is still going on.");
    expect(box).toHaveTextContent("It started in March 2025.");
    expect(box).toHaveTextContent("FDA put it in Class II, its middle level");
    expect(box).toHaveTextContent("2 earlier recalls (2019 to 2021) are finished.");
    expect(box).toHaveTextContent("Yes, 1,234 reports to FDA from 2016 to 2026.");
    expect(box).toHaveTextContent("Of these, 12 mention a death and 1,200 describe the device not working as expected.");
    expect(box).toHaveTextContent("A report to FDA is not proof");
    expect(within(box).getByRole("link", { name: "FDA's recall database" })).toHaveAttribute("href", FDA_RECALLS_URL);
    expect(within(box).getByRole("link", { name: "The recall list below" })).toHaveAttribute("href", "#recalls-heading");
  });

  it("says when every recall is finished, and names the most serious class", () => {
    const box = show({
      recalls: { ...NONE, total: 4, completed: 1, terminated: 3, past_class: "Class I",
        past_first: "2015-01-01", past_latest: "2024-06-01" },
      reports: REPORTS,
    }, "manufacturer");
    expect(box).toHaveTextContent("Have this company's devices been recalled?");
    expect(box).toHaveTextContent("Yes, but all 4 recalls are finished.");
    expect(box).toHaveTextContent("The first was in 2015, the latest in 2024.");
    expect(box).toHaveTextContent("FDA put the most serious one in Class I, its most serious level");
    expect(box).not.toHaveTextContent("Yes, and");
  });

  it("never calls a device safe: no recalls found means none in our data", () => {
    const box = show({ recalls: NONE, reports: { ...REPORTS, total: 0, deaths: 0, malfunctions: 0, first_year: null, last_year: null } });
    expect(box).toHaveTextContent("No recalls found in the FDA data we hold.");
    expect(box).toHaveTextContent("It does not mean there are no problems.");
    expect(box).toHaveTextContent("No reports to FDA found");
    expect(box).not.toHaveTextContent(/\bsafe\b/i);
    expect(within(box).queryByRole("link", { name: "The recall list below" })).toBeNull();
  });

  it("keeps FDA's own terms in the folded details", () => {
    const box = show({ recalls: { ...NONE, total: 1, terminated: 1, past_class: "Class III", past_first: "2020-02-02", past_latest: "2020-02-02" }, reports: REPORTS });
    expect(box).toHaveTextContent("Yes, but the recall is finished.");
    expect(box).toHaveTextContent("It was in 2020.");
    const details = within(box).getByText("FDA details and what the words mean").closest("details")!;
    expect(details).toHaveTextContent("Terminated:");
    expect(details).toHaveTextContent("FDA has confirmed it is done.");
    expect(details).toHaveTextContent("MAUDE adverse-event reports");
  });

  it("shows the reports part alone when the API cannot say about recalls", () => {
    const box = show({ recalls: null, reports: REPORTS }, "product_code");
    expect(box).not.toHaveTextContent("been recalled?");
    expect(box).toHaveTextContent("Have people reported problems with them?");
  });
});
