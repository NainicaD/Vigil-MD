import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { SearchHit } from "../api/types";
import { recallTagText } from "../lib/recallTag";
import { SearchResults } from "./SearchResults";

const hit = (over: Partial<SearchHit>): SearchHit => ({
  id: "device|dev:1", kind: "device", entity_id: "dev:1", title: "Acme Pump", subtitle: "Acme Co.",
  reports: 10, deaths: 0, injuries: 0, product_codes: ["FRN"], recalls: 0, enforcement: 0, open_recalls: 0, ...over,
});

describe("recall tag on a search result", () => {
  it("answers 'was it recalled?' in words", () => {
    expect(recallTagText(hit({ recalls: 3, open_recalls: 1 }))).toBe("Recall still going on");
    expect(recallTagText(hit({ recalls: 3, open_recalls: 2 }))).toBe("2 recalls still going on");
    expect(recallTagText(hit({ recalls: 3, open_recalls: 0 }))).toBe("Past recalls only");
    expect(recallTagText(hit({ recalls: 0, open_recalls: 0 }))).toBe("No recalls found");
  });

  it("shows nothing when the API does not say (an older API)", () => {
    expect(recallTagText(hit({ open_recalls: undefined }))).toBeNull();
    expect(recallTagText(hit({ open_recalls: null }))).toBeNull();
  });

  it("is shown on the result", () => {
    render(
      <MemoryRouter>
        <SearchResults hits={[hit({ recalls: 2, open_recalls: 1 })]} />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: /Acme Pump/ })).toHaveTextContent("Recall still going on");
  });
});
