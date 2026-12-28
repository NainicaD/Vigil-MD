/* eslint-disable no-restricted-globals -- checks the log-in session after a password change (sessionStorage) */
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiMessageError } from "../api/errors";
import type { HistoryResponse, SearchHit } from "../api/types";
import { AuthProvider } from "../auth/AuthProvider";
import { ChatProvider } from "../chat/ChatProvider";
import { Layout } from "../components/Layout";
import answered from "../mocks/answers/answered.json";
import { forgetRecentSearches } from "../hooks/useRecentSearches";
import { ACCOUNT_DELETED, HISTORY_DELETED, HISTORY_PRIVACY, NO_RECOVERY_CODE, PASSWORD_CHANGED } from "../auth/privacy";
import { SESSION_KEY } from "../auth/authStore";
import { HISTORY_LOGIN_MESSAGE, HistoryPage } from "./HistoryPage";
import { LoginPage } from "./LoginPage";
import { SearchPage } from "./SearchPage";

const login = vi.fn();
const me = vi.fn();
const history = vi.fn();
const recordSearch = vi.fn();
const answer = vi.fn();
const search = vi.fn();
const deleteHistory = vi.fn();
const deleteAccount = vi.fn();
const newRecoveryCode = vi.fn();
const changePassword = vi.fn();
vi.mock("../api/client", () => ({
  api: {
    login: (...a: unknown[]) => login(...a),
    me: (...a: unknown[]) => me(...a),
    history: (...a: unknown[]) => history(...a),
    recordSearch: (...a: unknown[]) => recordSearch(...a),
    answer: (...a: unknown[]) => answer(...a),
    search: (...a: unknown[]) => search(...a),
    deleteHistory: (...a: unknown[]) => deleteHistory(...a),
    deleteAccount: (...a: unknown[]) => deleteAccount(...a),
    newRecoveryCode: (...a: unknown[]) => newRecoveryCode(...a),
    changePassword: (...a: unknown[]) => changePassword(...a),
  },
}));

const DATA: HistoryResponse = {
  chat: [
    {
      question: "Was the AcmeAir CPAP recalled, and why?",
      entity: { entity_type: "device", entity_id: "dev:000000acme01" },
      about: "AcmeAir CPAP",
      answer: answered as HistoryResponse["chat"][number]["answer"],
      created_at: "2026-11-29T14:05:00+00:00",
    },
  ],
  views: [
    { kind: "device", entity_id: "dev:1", title: "AcmeAir CPAP", subtitle: "Acme Co.", created_at: "2026-11-29T14:06:00+00:00" },
    { kind: "device", entity_id: "dev:1", title: "AcmeAir CPAP", subtitle: "Acme Co.", created_at: "2026-11-29T13:00:00+00:00" },
    { kind: "manufacturer", entity_id: "acme co", title: "Acme Co.", subtitle: null, created_at: "2026-11-29T12:00:00+00:00" },
  ],
  searches: [
    { query: "acme", created_at: "2026-11-29T14:00:00+00:00" },
    { query: "ACME", created_at: "2026-11-29T11:00:00+00:00" },
  ],
};

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <ChatProvider>
          <Layout>
            <Routes>
              <Route path="/" element={<SearchPage />} />
              <Route path="/login" element={<LoginPage />} />
              <Route path="/history" element={<HistoryPage />} />
              <Route path="/device/:kind/:entityId" element={<p>Device page</p>} />
            </Routes>
          </Layout>
        </ChatProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

async function logIn() {
  await userEvent.click(screen.getByRole("link", { name: /^log in$/i }));
  await userEvent.type(screen.getByLabelText(/^username$/i), "emma");
  await userEvent.type(screen.getByLabelText(/^password$/i), "s3cret pass");
  await userEvent.click(screen.getByRole("button", { name: /^log in$/i }));
  // The header shows the user before the login page has sent them back; wait for that too, or a
  // slow machine (CI) still sees the login form.
  await waitFor(() => expect(screen.queryByRole("heading", { name: /^log in$/i })).not.toBeInTheDocument());
}

beforeEach(() => {
  forgetRecentSearches();
  login.mockReset().mockResolvedValue({ access_token: "t", token_type: "bearer" });
  me.mockReset().mockResolvedValue({ username: "emma", full_name: "Emma W" });
  history.mockReset().mockResolvedValue(DATA);
  recordSearch.mockReset().mockResolvedValue(undefined);
  answer.mockReset().mockResolvedValue(answered);
  search.mockReset();
  deleteHistory.mockReset().mockResolvedValue(undefined);
  deleteAccount.mockReset().mockResolvedValue(undefined);
  newRecoveryCode.mockReset().mockResolvedValue({ recovery_code: "ABCD-EFGH-JKMN-PQRS" });
  changePassword.mockReset().mockResolvedValue({ access_token: "new-token", token_type: "bearer" });
  sessionStorage.clear();
});

describe("HistoryPage", () => {
  it("asks visitors to log in and loads nothing", () => {
    renderAt("/history");
    expect(screen.getByText(HISTORY_LOGIN_MESSAGE, { exact: false })).toBeInTheDocument();
    expect(history).not.toHaveBeenCalled();
  });

  it("logging in from the page comes back to it and shows the history", async () => {
    renderAt("/history");
    await userEvent.click(within(screen.getByRole("main")).getByRole("link", { name: /log in/i }));
    await userEvent.type(screen.getByLabelText(/^username$/i), "emma");
    await userEvent.type(screen.getByLabelText(/^password$/i), "s3cret pass");
    await userEvent.click(screen.getByRole("button", { name: /^log in$/i }));
    expect(await screen.findByRole("heading", { name: "Questions you asked" })).toBeInTheDocument();
    expect(history).toHaveBeenCalledTimes(1);
  });

  it("shows questions with their saved answers, deduplicated pages and searches", async () => {
    renderAt("/");
    await logIn();
    await userEvent.click(screen.getByRole("link", { name: /^history$/i }));

    const chat = await screen.findByRole("region", { name: "Questions you asked" });
    expect(within(chat).getByText("Was the AcmeAir CPAP recalled, and why?")).toBeInTheDocument();
    expect(within(chat).getByText(/about AcmeAir CPAP/)).toBeInTheDocument();
    expect(within(chat).getByText("Show the answer")).toBeInTheDocument();

    const views = screen.getByRole("region", { name: "Device pages you opened" });
    const links = within(views).getAllByRole("link");
    expect(links).toHaveLength(2); // the same device twice is shown once
    expect(links[0]).toHaveAttribute("href", "/device/device/dev%3A1");

    const searches = screen.getByRole("region", { name: "Searches you used" });
    expect(within(searches).getAllByRole("link")).toHaveLength(1); // "acme" and "ACME" are one
    expect(within(searches).getByRole("link", { name: "acme" })).toHaveAttribute("href", "/?q=acme");
  });

  it("Ask again sends the same question about the same device and opens the chat", async () => {
    renderAt("/");
    await logIn();
    await userEvent.click(screen.getByRole("link", { name: /^history$/i }));
    await userEvent.click(await screen.findByRole("button", { name: /ask again/i }));
    expect(answer).toHaveBeenCalledWith(
      "Was the AcmeAir CPAP recalled, and why?",
      { entity_type: "device", entity_id: "dev:000000acme01" },
      { about: "AcmeAir CPAP" },
    );
  });

  it("shows the API's message and can try again", async () => {
    // first the search box's recent searches (after logging in on "/"), then the History page
    history.mockResolvedValueOnce(DATA).mockRejectedValueOnce(new ApiMessageError(503, "error", "Your history can't be loaded right now."));
    renderAt("/");
    await logIn();
    await userEvent.click(screen.getByRole("link", { name: /^history$/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Your history can't be loaded right now.");
    await userEvent.click(screen.getByRole("button", { name: /try again/i }));
    expect(await screen.findByRole("heading", { name: "Questions you asked" })).toBeInTheDocument();
  });

  it("shows empty states", async () => {
    history.mockResolvedValue({ chat: [], views: [], searches: [] });
    renderAt("/");
    await logIn();
    await userEvent.click(screen.getByRole("link", { name: /^history$/i }));
    expect(await screen.findByText(/no questions yet/i)).toBeInTheDocument();
    expect(screen.getByText(/no device pages yet/i)).toBeInTheDocument();
    expect(screen.getByText(/no searches yet/i)).toBeInTheDocument();
  });
});

describe("saving searches", () => {
  const hit: SearchHit = {
    id: "device|dev:1", kind: "device", entity_id: "dev:1", title: "AcmeAir CPAP", subtitle: "Acme Co.",
    reports: 10, deaths: 0, injuries: 0, product_codes: ["ZZZ"],
  };

  it("saves the search when a logged-in user opens a result", async () => {
    search.mockResolvedValue({ query: "acme", hits: [hit] });
    renderAt("/");
    await logIn();
    await userEvent.type(screen.getByLabelText(/device, company or product code/i), "acme");
    await userEvent.click(await screen.findByRole("link", { name: /acmeair cpap/i }));
    expect(recordSearch).toHaveBeenCalledWith("acme");
    expect(await screen.findByText("Device page")).toBeInTheDocument();
  });

  it("saves nothing for visitors", async () => {
    search.mockResolvedValue({ query: "acme", hits: [hit] });
    renderAt("/");
    await userEvent.type(screen.getByLabelText(/device, company or product code/i), "acme");
    await userEvent.click(await screen.findByRole("link", { name: /acmeair cpap/i }));
    expect(recordSearch).not.toHaveBeenCalled();
  });
});

describe("HistoryPage: privacy and deleting", () => {
  async function openHistory() {
    renderAt("/");
    await logIn();
    await userEvent.click(screen.getByRole("link", { name: /^history$/i }));
    await screen.findByRole("heading", { name: "Questions you asked" });
  }

  it("says what is saved, for how long, and that only the user sees it", async () => {
    await openHistory();
    expect(screen.getByText(HISTORY_PRIVACY)).toBeInTheDocument();
    expect(HISTORY_PRIVACY).toMatch(/Only you can see them/);
    expect(HISTORY_PRIVACY).toMatch(/15 days/);   // the bucket's lifecycle rule (Deployment/README.md)
  });

  it("deletes the history only after a confirmation, then reloads it", async () => {
    await openHistory();
    await userEvent.click(screen.getByRole("button", { name: "Delete my history…" }));
    expect(deleteHistory).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(deleteHistory).not.toHaveBeenCalled();

    history.mockResolvedValue({ chat: [], views: [], searches: [] });
    await userEvent.click(screen.getByRole("button", { name: "Delete my history…" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete my history" }));
    expect(deleteHistory).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(HISTORY_DELETED)).toBeInTheDocument();
    expect(await screen.findByText(/No questions yet/)).toBeInTheDocument();
    // the History page's own calls (the search box's recent searches ask with limit 10)
    expect(history.mock.calls.filter((c) => c[0]?.limit !== 10)).toHaveLength(2);
  });

  it("deleting the account needs the password, shows a wrong one, then logs out", async () => {
    await openHistory();
    const form = screen.getByRole("form", { name: "Delete my account" });
    await userEvent.click(within(form).getByRole("button", { name: "Delete my account" }));
    expect(deleteAccount).not.toHaveBeenCalled();
    expect(within(form).getByRole("alert")).toHaveTextContent(/Enter your password/);

    deleteAccount.mockRejectedValueOnce(new ApiMessageError(401, "unauthorized", "Wrong password."));
    await userEvent.type(within(form).getByLabelText("Password"), "nope");
    await userEvent.click(within(form).getByRole("button", { name: "Delete my account" }));
    expect(await within(form).findByText("Wrong password.")).toBeInTheDocument();

    await userEvent.clear(within(form).getByLabelText("Password"));
    await userEvent.type(within(form).getByLabelText("Password"), "s3cret pass");
    await userEvent.click(within(form).getByRole("button", { name: "Delete my account" }));
    expect(deleteAccount).toHaveBeenLastCalledWith("s3cret pass");
    expect(await screen.findByText(ACCOUNT_DELETED)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /^log in$/i })).toBeInTheDocument(); // logged out
  });
  it("asks an account without a recovery code to make one, and shows the new code once", async () => {
    me.mockResolvedValue({ username: "emma", full_name: "Emma W", has_recovery_code: false });
    await openHistory();
    const account = screen.getByRole("region", { name: "Account" });
    expect(within(account).getByText(NO_RECOVERY_CODE)).toBeInTheDocument();

    const form = within(account).getByRole("form", { name: "New recovery code" });
    await userEvent.click(within(form).getByRole("button", { name: /make a new recovery code/i }));
    expect(newRecoveryCode).not.toHaveBeenCalled();
    expect(within(form).getByRole("alert")).toHaveTextContent(/enter your password/i);

    newRecoveryCode.mockRejectedValueOnce(new ApiMessageError(401, "unauthorized", "Wrong password."));
    await userEvent.type(within(form).getByLabelText("Password"), "nope");
    await userEvent.click(within(form).getByRole("button", { name: /make a new recovery code/i }));
    expect(await within(form).findByText("Wrong password.")).toBeInTheDocument();

    await userEvent.clear(within(form).getByLabelText("Password"));
    await userEvent.type(within(form).getByLabelText("Password"), "s3cret pass");
    await userEvent.click(within(form).getByRole("button", { name: /make a new recovery code/i }));
    expect(newRecoveryCode).toHaveBeenLastCalledWith("s3cret pass");
    expect(await within(account).findByLabelText("Your recovery code")).toHaveTextContent("ABCD-EFGH-JKMN-PQRS");
    await userEvent.click(within(account).getByLabelText(/i have saved my recovery code/i));
    await userEvent.click(within(account).getByRole("button", { name: "Done" }));
    expect(within(account).queryByLabelText("Your recovery code")).not.toBeInTheDocument();
    expect(within(account).queryByText(NO_RECOVERY_CODE)).not.toBeInTheDocument(); // it has one now
  });

  it("changes the password, keeps this tab logged in with the new token", async () => {
    me.mockResolvedValue({ username: "emma", full_name: "Emma W", has_recovery_code: true });
    await openHistory();
    const form = screen.getByRole("form", { name: "Change password" });
    await userEvent.type(within(form).getByLabelText(/^current password$/i), "s3cret pass");
    await userEvent.type(within(form).getByLabelText(/^new password$/i), "a new password");
    await userEvent.type(within(form).getByLabelText(/^confirm new password$/i), "a different one");
    await userEvent.click(within(form).getByRole("button", { name: /^change password$/i }));
    expect(changePassword).not.toHaveBeenCalled();
    expect(within(form).getByText("The passwords don't match.")).toBeInTheDocument();

    await userEvent.clear(within(form).getByLabelText(/^confirm new password$/i));
    await userEvent.type(within(form).getByLabelText(/^confirm new password$/i), "a new password");
    await userEvent.click(within(form).getByRole("button", { name: /^change password$/i }));
    expect(changePassword).toHaveBeenCalledWith("s3cret pass", "a new password");
    expect(await within(form).findByText(PASSWORD_CHANGED)).toBeInTheDocument();
    expect(JSON.parse(sessionStorage.getItem(SESSION_KEY) ?? "{}").token).toBe("new-token");
    expect(screen.getByText(/signed in as/i)).toBeInTheDocument();
  });
});
