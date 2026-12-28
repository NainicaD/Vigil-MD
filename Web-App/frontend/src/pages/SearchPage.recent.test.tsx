import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { HistoryResponse, SearchHit } from "../api/types";
import { AuthContext, type AuthController } from "../auth/authStore";
import { forgetRecentSearches, newestUnique } from "../hooks/useRecentSearches";
import { SearchPage } from "./SearchPage";

const search = vi.fn();
const history = vi.fn();
const recordSearch = vi.fn();
vi.mock("../api/client", () => ({
  api: {
    search: (...a: unknown[]) => search(...a),
    history: (...a: unknown[]) => history(...a),
    recordSearch: (...a: unknown[]) => recordSearch(...a),
  },
}));

const searches = (...queries: string[]): HistoryResponse => ({
  chat: [],
  views: [],
  searches: queries.map((query, i) => ({ query, created_at: `2026-11-30T12:0${i}:00+00:00` })),
});

const hit: SearchHit = {
  id: "device|dev:1", kind: "device", entity_id: "dev:1", title: "Acme Pump", subtitle: "Acme Co.",
  reports: 3, deaths: 0, injuries: 0, product_codes: ["ZZZ"],
};

function controller(token: string | null): AuthController {
  return {
    user: token ? { username: "emma", full_name: null } : null,
    token,
    login: vi.fn(),
    register: vi.fn(),
    deleteAccount: vi.fn(),
    changePassword: vi.fn(),
    newRecoveryCode: vi.fn(),
    logout: vi.fn(),
  };
}

function renderPage(token: string | null = "t1") {
  return render(
    <AuthContext.Provider value={controller(token)}>
      <MemoryRouter>
        <Routes>
          <Route path="/" element={<SearchPage />} />
          <Route path="/device/:kind/:entityId" element={<p>Device page</p>} />
        </Routes>
      </MemoryRouter>
    </AuthContext.Provider>,
  );
}

const box = () => screen.getByLabelText(/device, company or product code/i);

beforeEach(() => {
  forgetRecentSearches();
  search.mockReset().mockResolvedValue({ query: "acme", hits: [hit] });
  history.mockReset().mockResolvedValue(searches("acme", "ACME ", "pump", "cpap", "stent", "valve", "lens"));
  recordSearch.mockReset().mockResolvedValue(undefined);
});

describe("recent searches under the search box", () => {
  it("shows the newest 5, each once, when a logged-in user is in the empty box", async () => {
    renderPage();
    const list = await screen.findByRole("listbox", { name: "Recent searches" });
    const options = within(list).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["acme", "pump", "cpap", "stent", "valve"]);
    expect(history).toHaveBeenCalledTimes(1);
    expect(history.mock.calls[0]?.[0]).toMatchObject({ limit: 10 });
    expect(box()).toHaveAttribute("aria-expanded", "true");
  });

  it("shows nothing and asks for nothing when no one is logged in", async () => {
    renderPage(null);
    await userEvent.click(box());
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(history).not.toHaveBeenCalled();
  });

  it("runs a search when one is clicked", async () => {
    renderPage();
    await userEvent.click(await screen.findByRole("option", { name: "pump" }));
    expect(box()).toHaveValue("pump");
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    expect(search.mock.calls[0]?.[0]).toBe("pump");
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("works with the arrow keys, Enter and Escape", async () => {
    renderPage();
    await screen.findByRole("listbox");
    await userEvent.keyboard("{ArrowDown}{ArrowDown}");
    expect(screen.getByRole("option", { name: "pump" })).toHaveAttribute("aria-selected", "true");
    expect(box()).toHaveAttribute("aria-activedescendant", "recent-search-1");
    await userEvent.keyboard("{ArrowUp}{ArrowUp}");
    expect(screen.getByRole("option", { name: "valve" })).toHaveAttribute("aria-selected", "true");

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(box()).toHaveAttribute("aria-expanded", "false");
    await userEvent.keyboard("{ArrowDown}"); // opens it again
    expect(screen.getByRole("option", { name: "acme" })).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{Enter}");
    expect(box()).toHaveValue("acme");
  });

  it("hides while typing and comes back when the box is empty again", async () => {
    renderPage();
    await screen.findByRole("listbox");
    await userEvent.type(box(), "a");
    expect(screen.queryByRole("listbox")).toBeNull();
    await userEvent.clear(box());
    expect(screen.getByRole("listbox")).toBeInTheDocument();
  });

  it("adds an opened search to the top without asking the API again", async () => {
    const { unmount } = renderPage();
    await screen.findByRole("listbox");
    await userEvent.type(box(), "dream");
    await userEvent.click(await screen.findByRole("link", { name: /acme pump/i }));
    expect(recordSearch).toHaveBeenCalledWith("dream");
    unmount();

    renderPage();
    const options = within(await screen.findByRole("listbox")).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["dream", "acme", "pump", "cpap", "stent"]);
    expect(history).toHaveBeenCalledTimes(1);
  });

  it("asks again after a new login (another token)", async () => {
    const { unmount } = renderPage("t1");
    await screen.findByRole("listbox");
    unmount();
    history.mockResolvedValue(searches("other"));
    renderPage("t2");
    expect(await screen.findByRole("option", { name: "other" })).toBeInTheDocument();
    expect(history).toHaveBeenCalledTimes(2);
  });

  it("shows no list when the history can't be read, and tries again next time", async () => {
    history.mockRejectedValueOnce(new Error("down"));
    const { unmount } = renderPage();
    await waitFor(() => expect(history).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("listbox")).toBeNull();
    unmount();
    renderPage();
    expect(await screen.findByRole("listbox")).toBeInTheDocument();
    expect(history).toHaveBeenCalledTimes(2);
  });

  it("shows no list for a user with no saved searches", async () => {
    history.mockResolvedValue(searches());
    renderPage();
    await waitFor(() => expect(history).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("listbox")).toBeNull();
  });
});

describe("newestUnique", () => {
  it("keeps the first of each search, ignoring case and spaces, at most 5", () => {
    expect(newestUnique([" Acme", "acme", "", "  ", "b", "c", "d", "e", "f"])).toEqual(["Acme", "b", "c", "d", "e"]);
  });
});
