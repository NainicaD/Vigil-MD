import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { Premarket } from "../../api/types";
import insulinPage from "../../mocks/entities/device-acme-insulin.json";
import { PremarketList } from "./PremarketList";

const insulin = insulinPage.premarket as Premarket;
const first = insulin.shown[0]!;

function show(premarket: Premarket, kind: "device" | "product_code" | "manufacturer" = "device") {
  return render(
    <MemoryRouter>
      <PremarketList premarket={premarket} kind={kind} />
    </MemoryRouter>,
  );
}

describe("PremarketList", () => {
  it("lists PMAs with a link to their page and to FDA, then other kinds, and always the note", () => {
    show(insulin);
    const section = screen.getByRole("region", { name: "Premarket approval and clearance" });
    expect(section).toHaveTextContent("2 premarket submissions.");
    const [pma, k] = within(section).getAllByRole("listitem") as [HTMLElement, HTMLElement];
    expect(within(pma).getByRole("link", { name: "P000001" })).toHaveAttribute("href", "/pma/P000001");
    expect(pma).toHaveTextContent("Approved (APPR)");
    expect(pma).toHaveTextContent("2015-04-20");
    expect(pma).toHaveTextContent("Supplements its GUDID records name: S003");
    const fda = within(pma).getByRole("link", { name: "FDA record of P000001" });
    expect(fda).toHaveAttribute("href", "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpma/pma.cfm?id=P000001");
    expect(fda).toHaveAttribute("rel", "noopener noreferrer");
    expect(k).toHaveTextContent("510(k)");
    expect(k).toHaveTextContent("Premarket notification (clearance)");
    expect(within(k).getByRole("link", { name: "FDA record of K000002" })).toHaveAttribute(
      "href", "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpmn/pmn.cfm?ID=K000002");
    expect(section).toHaveTextContent(insulin.note);
  });

  it("says a PMA number missing from FDA's data plainly, without a page link", () => {
    const row = { ...first, in_fda_data: false, device_name: null };
    show({ ...insulin, total: 1, shown: [row] });
    expect(screen.queryByRole("link", { name: "P000001" })).not.toBeInTheDocument();
    expect(screen.getByText("Not in the FDA PMA data we hold.")).toBeInTheDocument();
  });

  it("an empty list explains itself per kind of page, and still shows the note", () => {
    show({ total: 0, pma_total: 0, note: "Note text", shown: [] }, "product_code");
    expect(screen.getByText("No PMA has this product code.")).toBeInTheDocument();
    expect(screen.getByText("Note text")).toBeInTheDocument();
  });

  it("counts PMAs on product code and company pages, and says when only some are shown", () => {
    show({ ...insulin, total: 60, shown: [first] }, "manufacturer");
    expect(screen.getByText(/60 PMAs\. Showing 1\./)).toBeInTheDocument();
  });
});
