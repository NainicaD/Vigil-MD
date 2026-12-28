import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AuthContext, type AuthController } from "../auth/authStore";
import { ChatContext, type ChatController } from "../chat/chatStore";
import { SearchPage } from "./SearchPage";

const search = vi.fn();
const history = vi.fn();
vi.mock("../api/client", () => ({
  api: { search: (...a: unknown[]) => search(...a), history: (...a: unknown[]) => history(...a) },
}));

const loggedIn: AuthController = {
  user: { username: "emma", full_name: null },
  token: "t",
  login: vi.fn(),
  register: vi.fn(),
  deleteAccount: vi.fn(),
  changePassword: vi.fn(),
  newRecoveryCode: vi.fn(),
  logout: vi.fn(),
};

function renderPage({ auth = null, chat = null }: { auth?: AuthController | null; chat?: ChatController | null } = {}) {
  const wrap = (node: ReactNode) => (chat ? <ChatContext.Provider value={chat}>{node}</ChatContext.Provider> : node);
  return render(
    <MemoryRouter>
      <AuthContext.Provider value={auth}>{wrap(<SearchPage />)}</AuthContext.Provider>
    </MemoryRouter>,
  );
}

const quick = () => screen.queryByRole("region", { name: "Other ways to start" });

beforeEach(() => {
  search.mockReset().mockResolvedValue({ query: "", hits: [] });
  history.mockReset().mockResolvedValue({ chat: [], views: [], searches: [] });
});

describe("SearchPage quick-start cards (UI audit §5.3)", () => {
  it("shows only the recalls card to a visitor without the assistant", () => {
    renderPage();
    const cards = within(quick()!);
    expect(cards.getByRole("link", { name: /browse recalls/i })).toHaveAttribute("href", "/recalls");
    expect(cards.queryByRole("button", { name: /ask a question/i })).toBeNull();
    expect(cards.queryByRole("link", { name: /your questions and pages/i })).toBeNull();
    expect(cards.queryByRole("link", { name: /your watched devices/i })).toBeNull();
  });

  it("adds History and Watchlist cards when logged in", () => {
    renderPage({ auth: loggedIn });
    const cards = within(quick()!);
    expect(cards.getByRole("link", { name: /your questions and pages/i })).toHaveAttribute("href", "/history");
    expect(cards.getByRole("link", { name: /your watched devices/i })).toHaveAttribute("href", "/watchlist");
  });

  it("opens the assistant from the Ask card when there is one", async () => {
    const setOpen = vi.fn();
    renderPage({ chat: { setOpen } as unknown as ChatController });
    await userEvent.click(within(quick()!).getByRole("button", { name: /ask a question/i }));
    expect(setOpen).toHaveBeenCalledWith(true);
  });

  it("hides the cards while something is typed and brings them back when the box is cleared", async () => {
    renderPage();
    const box = screen.getByLabelText(/device, company or product code/i);
    await userEvent.type(box, "acme");
    expect(quick()).toBeNull();
    await userEvent.clear(box);
    expect(quick()).not.toBeNull();
  });
});
