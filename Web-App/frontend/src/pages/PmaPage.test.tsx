import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { NotFoundError, ServiceUnavailableError } from "../api/errors";
import type { PmaRecord } from "../api/types";
import pmaFile from "../mocks/pma.json";
import { PMA_NOTE, PmaPage } from "./PmaPage";

const record = pmaFile.records[0] as PmaRecord;
const pma = vi.fn();
vi.mock("../api/client", () => ({ api: { pma: (...args: unknown[]) => pma(...args) } }));

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/pma/:pmaNumber" element={<PmaPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

// Braces matter: a function returned from beforeEach is run by Vitest as cleanup.
beforeEach(() => {
  pma.mockReset();
});

describe("PmaPage", () => {
  it("shows the approval, the devices that cite it and every decision, original first", async () => {
    pma.mockResolvedValue(record);
    renderAt("/pma/P000001");
    expect(await screen.findByRole("heading", { level: 1, name: record.pma.device_name! })).toBeInTheDocument();
    expect(pma).toHaveBeenCalledWith("P000001", expect.anything());
    const facts = screen.getByRole("region", { name: "Original approval" });
    expect(facts).toHaveTextContent("Approved (APPR)");
    expect(facts).toHaveTextContent(PMA_NOTE);
    const devices = screen.getByRole("region", { name: "Devices on this site that cite it" });
    expect(within(devices).getByRole("link", { name: /Acme GlucoSense/ })).toHaveAttribute(
      "href", "/device/device/dev%3A000000acme03");
    const decisions = within(screen.getByRole("region", { name: "Decisions" })).getAllByRole("listitem");
    expect(decisions).toHaveLength(4);
    expect(decisions[0]).toHaveTextContent("Original");
    expect(decisions[2]).toHaveTextContent("OK30"); // an undocumented code as written
    expect(within(decisions[1]!).getByRole("link", { name: "FDA record" })).toHaveAttribute(
      "href", "https://www.accessdata.fda.gov/scripts/cdrh/cfdocs/cfpma/pma.cfm?id=P000001S003");
  });

  it("an unknown number is a plain not-found page", async () => {
    pma.mockRejectedValue(new NotFoundError());
    renderAt("/pma/P999999");
    expect(await screen.findByRole("heading", { name: "PMA not found" })).toBeInTheDocument();
  });

  it("a failing service shows its message", async () => {
    pma.mockRejectedValue(new ServiceUnavailableError("server"));
    renderAt("/pma/P000001");
    expect(await screen.findByText(/./, { selector: ".notice" })).toBeInTheDocument();
  });
});
