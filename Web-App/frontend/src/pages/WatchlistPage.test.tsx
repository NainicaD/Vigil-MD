import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiMessageError } from "../api/errors";
import type { SearchHit, Watchlist } from "../api/types";
import { AuthProvider } from "../auth/AuthProvider";
import { ChatProvider } from "../chat/ChatProvider";
import { Layout } from "../components/Layout";
import { LoginPage } from "./LoginPage";
import { WatchlistLinkPage } from "./WatchlistLinkPage";
import { WATCHLIST_LOGIN_MESSAGE, WatchlistPage } from "./WatchlistPage";

const fns = {
  login: vi.fn(), me: vi.fn(), search: vi.fn(), watchlist: vi.fn(), saveWatchlist: vi.fn(),
  setWatchlistEmail: vi.fn(), deleteWatchlist: vi.fn(), confirmWatchlistEmail: vi.fn(),
  unsubscribeWatchlist: vi.fn(),
};
vi.mock("../api/client", () => ({
  api: new Proxy({}, { get: (_t, name: string) => (...a: unknown[]) => (fns as Record<string, (...x: unknown[]) => unknown>)[name]?.(...a) }),
}));

const EMPTY: Watchlist = { devices: [], companies: [], email: null, pending_email: null, status: "none", limits: { devices: 20, companies: 10 } };
const hit = (kind: SearchHit["kind"], id: string, title: string): SearchHit => ({
  id: `${kind}|${id}`, kind, entity_id: id, title, subtitle: "Acme Co.", reports: 1, deaths: 0, injuries: 0, product_codes: [],
});

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <ChatProvider>
          <Layout>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/watchlist" element={<WatchlistPage />} />
              <Route path="/watchlist/confirm" element={<WatchlistLinkPage action="confirm" />} />
            </Routes>
          </Layout>
        </ChatProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

async function logIn() {
  await userEvent.click(screen.getAllByRole("link", { name: /^log in$/i })[0]!);   // the header's
  await userEvent.type(screen.getByLabelText(/^username$/i), "emma");
  await userEvent.type(screen.getByLabelText(/^password$/i), "s3cret pass");
  await userEvent.click(screen.getByRole("button", { name: /^log in$/i }));
  // Wait until the login page has sent the user back (the header changes first).
  await waitFor(() => expect(screen.queryByRole("heading", { name: /^log in$/i })).not.toBeInTheDocument());
}

beforeEach(() => {
  Object.values(fns).forEach((f) => f.mockReset());
  fns.login.mockResolvedValue({ access_token: "t", token_type: "bearer" });
  fns.me.mockResolvedValue({ username: "emma", full_name: null });
  fns.watchlist.mockResolvedValue(EMPTY);
  fns.search.mockResolvedValue({ query: "acme", hits: [hit("device", "dev:1", "AcmeAir CPAP"), hit("manufacturer", "acme", "Acme Co."), hit("product_code", "ZZZ", "Code")] });
});

describe("WatchlistPage", () => {
  it("asks visitors to log in", () => {
    renderAt("/watchlist");
    expect(screen.getByText(new RegExp(WATCHLIST_LOGIN_MESSAGE))).toBeInTheDocument();
  });

  it("adds a device and a company from search, but not product codes", async () => {
    renderAt("/watchlist");
    await logIn();
    expect(await screen.findByRole("heading", { name: "Devices (0 of 20)" })).toBeInTheDocument();
    fns.saveWatchlist.mockResolvedValueOnce({ ...EMPTY, devices: [{ entity_id: "dev:1", title: "AcmeAir CPAP" }] });
    await userEvent.type(screen.getByLabelText("Search"), "acme");
    await userEvent.click(await screen.findByRole("button", { name: "Add AcmeAir CPAP" }));
    expect(fns.saveWatchlist).toHaveBeenLastCalledWith(["dev:1"], []);
    expect(await screen.findByRole("heading", { name: "Devices (1 of 20)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add AcmeAir CPAP" })).toHaveTextContent("Added");
    expect(screen.queryByRole("button", { name: "Add Code" })).not.toBeInTheDocument();

    fns.saveWatchlist.mockResolvedValueOnce({ ...EMPTY, devices: [], companies: [] });
    await userEvent.click(screen.getByRole("button", { name: "Remove AcmeAir CPAP" }));
    expect(fns.saveWatchlist).toHaveBeenLastCalledWith([], []);
  });

  it("a full list cannot take more", async () => {
    const devices = Array.from({ length: 20 }, (_, i) => ({ entity_id: `dev:${i + 10}`, title: `D${i}` }));
    fns.watchlist.mockResolvedValue({ ...EMPTY, devices });
    renderAt("/watchlist");
    await logIn();
    await userEvent.type(await screen.findByLabelText("Search"), "acme");
    expect(await screen.findByRole("button", { name: "Add AcmeAir CPAP" })).toHaveTextContent("List full");
    expect(screen.getByRole("button", { name: "Add AcmeAir CPAP" })).toBeDisabled();
    expect(screen.getByText(/the most it can hold/)).toHaveTextContent(
      "Your watchlist already has 20 devices, the most it can hold. To add another, first remove one below.",
    );
    expect(screen.getByRole("button", { name: "Add Acme Co." })).toBeEnabled();   // companies have room
  });

  it("sends a confirmation link and shows the API's error", async () => {
    renderAt("/watchlist");
    await logIn();
    const form = await screen.findByRole("form", { name: "Weekly e-mail address" });
    fns.setWatchlistEmail.mockRejectedValueOnce(new ApiMessageError(429, "rate_limited", "Too many confirmation e-mails."));
    await userEvent.type(within(form).getByLabelText("E-mail address"), "emma@example.com");
    await userEvent.click(within(form).getByRole("button", { name: "Send confirmation link" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many confirmation e-mails.");

    fns.setWatchlistEmail.mockResolvedValueOnce({ ...EMPTY, pending_email: "emma@example.com", status: "pending" });
    await userEvent.click(within(form).getByRole("button", { name: "Send confirmation link" }));
    expect(fns.setWatchlistEmail).toHaveBeenLastCalledWith("emma@example.com");
    expect(await screen.findByText(/We sent a confirmation link to/)).toHaveTextContent(
      "We sent a confirmation link to emma@example.com. The weekly e-mail starts once you click it.");
  });

  it("while a new address waits for its link, says the weekly e-mail still goes to the old one", async () => {
    fns.watchlist.mockResolvedValue({
      ...EMPTY, email: "emma@example.com", pending_email: "emma@work.example", status: "active",
    });
    renderAt("/watchlist");
    await logIn();
    const status = await screen.findByText(/Weekly e-mail goes to/);
    expect(status).toHaveTextContent(
      "Weekly e-mail goes to emma@example.com. We sent a confirmation link to emma@work.example; it takes over once you click it.");
    expect(screen.getByLabelText("E-mail address")).toHaveValue("emma@example.com");
  });
});

describe("WatchlistLinkPage", () => {
  it("confirms only when the button is pressed (mail scanners open links on their own)", async () => {
    fns.confirmWatchlistEmail.mockResolvedValue(undefined);
    renderAt("/watchlist/confirm?token=u1.abcdef");
    expect(fns.confirmWatchlistEmail).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(fns.confirmWatchlistEmail).toHaveBeenCalledWith("u1.abcdef"));
    expect(await screen.findByRole("status")).toHaveTextContent("your weekly e-mail is on");
  });
});
