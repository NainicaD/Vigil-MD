import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiMessageError } from "../api/errors";
import type { HistoryResponse, SearchHit } from "../api/types";
import { AuthProvider } from "../auth/AuthProvider";
import { ChatProvider } from "../chat/ChatProvider";
import { Layout } from "../components/Layout";
import answered from "../mocks/answers/answered.json";
import { HISTORY_LOGIN_MESSAGE, HistoryPage } from "./HistoryPage";
import { LoginPage } from "./LoginPage";
import { SearchPage } from "./SearchPage";

const login = vi.fn();
const me = vi.fn();
const history = vi.fn();
const recordSearch = vi.fn();
const answer = vi.fn();
const search = vi.fn();
vi.mock("../api/client", () => ({
  api: {
    login: (...a: unknown[]) => login(...a),
    me: (...a: unknown[]) => me(...a),
    history: (...a: unknown[]) => history(...a),
    recordSearch: (...a: unknown[]) => recordSearch(...a),
    answer: (...a: unknown[]) => answer(...a),
    search: (...a: unknown[]) => search(...a),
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
}

beforeEach(() => {
  login.mockReset().mockResolvedValue({ access_token: "t", token_type: "bearer" });
  me.mockReset().mockResolvedValue({ username: "emma", full_name: "Emma W" });
  history.mockReset().mockResolvedValue(DATA);
  recordSearch.mockReset().mockResolvedValue(undefined);
  answer.mockReset().mockResolvedValue(answered);
  search.mockReset();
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
    history.mockRejectedValueOnce(new ApiMessageError(503, "error", "Your history can't be loaded right now."));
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
