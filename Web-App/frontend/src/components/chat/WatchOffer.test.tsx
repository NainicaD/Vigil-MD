import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiMessageError } from "../../api/errors";
import type { Watchlist } from "../../api/types";
import { AuthContext, type AuthController } from "../../auth/authStore";
import { ChatProvider } from "../../chat/ChatProvider";
import { useChat, type PageEntity } from "../../chat/chatStore";
import { WatchOffer } from "./WatchOffer";

const watchlist = vi.fn();
const saveWatchlist = vi.fn();
vi.mock("../../api/client", () => ({
  api: {
    watchlist: (...args: unknown[]) => watchlist(...args),
    saveWatchlist: (...args: unknown[]) => saveWatchlist(...args),
  },
}));

const DEVICE: PageEntity = {
  entity: { entity_type: "device", entity_id: "dev:1" },
  title: "MiniMed 780G",
  company: { entity_id: "medtronic minimed", title: "Medtronic MiniMed" },
  watchable: true,
};

function list(devices: string[] = [], companies: string[] = [], status: Watchlist["status"] = "none"): Watchlist {
  const item = (id: string) => ({ entity_id: id, title: id });
  return {
    devices: devices.map(item),
    companies: companies.map(item),
    email: status === "active" ? "a@example.com" : null,
    pending_email: null,
    status,
    limits: { devices: 20, companies: 10 },
  };
}

const many = (n: number, prefix: string) => Array.from({ length: n }, (_, i) => `${prefix}${i}`);

function SetPage({ value }: { value: PageEntity | null }) {
  const { setPageEntity } = useChat();
  useEffect(() => setPageEntity(value), [setPageEntity, value]);
  return null;
}

/** The offer on a page, with a button that closes and reopens it (like the assistant panel). */
function Panel({ page }: { page: PageEntity | null }) {
  const [open, setOpen] = useState(true);
  return (
    <>
      <SetPage value={page} />
      <button type="button" onClick={() => setOpen(!open)}>
        toggle
      </button>
      {open && <WatchOffer />}
    </>
  );
}

function renderOffer(page: PageEntity | null, user: string | null = "alice") {
  const auth = { user: user ? { username: user, full_name: null } : null } as unknown as AuthController;
  return render(
    <MemoryRouter>
      <AuthContext.Provider value={auth}>
        <ChatProvider>
          <Panel page={page} />
        </ChatProvider>
      </AuthContext.Provider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  watchlist.mockReset();
  saveWatchlist.mockReset();
});

describe("watchlist offer in the assistant", () => {
  it("offers the device and its company, and adds the device", async () => {
    watchlist.mockResolvedValue(list());
    saveWatchlist.mockResolvedValue(list(["dev:1"]));
    renderOffer(DEVICE);
    expect(await screen.findByText(/Get a weekly e-mail/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add Medtronic MiniMed (company)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add MiniMed 780G" }));
    expect(saveWatchlist).toHaveBeenCalledWith(["dev:1"], []);
    expect(await screen.findByText(/to your watchlist\./)).toHaveTextContent("Added MiniMed 780G to your watchlist.");
    expect(screen.getByText(/Add your e-mail address on the Watchlist page/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open your watchlist" })).toHaveAttribute("href", "/watchlist");
  });

  it("keeps what is already on the list when adding the company", async () => {
    watchlist.mockResolvedValue(list(["other"], ["acme"], "active"));
    saveWatchlist.mockResolvedValue(list(["other"], ["acme", "medtronic minimed"], "active"));
    renderOffer(DEVICE);
    await userEvent.click(await screen.findByRole("button", { name: "Add Medtronic MiniMed (company)" }));
    expect(saveWatchlist).toHaveBeenCalledWith(["other"], ["acme", "medtronic minimed"]);
    expect(await screen.findByText(/Added/)).toHaveTextContent("Added Medtronic MiniMed to your watchlist.");
    expect(screen.queryByText(/Add your e-mail address/)).not.toBeInTheDocument();   // e-mail already on
  });

  it("says when the device is already on the watchlist", async () => {
    watchlist.mockResolvedValue(list(["dev:1"]));
    renderOffer(DEVICE);
    expect(await screen.findByText(/is on your watchlist/)).toHaveTextContent("MiniMed 780G is on your watchlist.");
    expect(screen.queryByRole("button", { name: "Add MiniMed 780G" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add Medtronic MiniMed (company)" })).toBeInTheDocument();
  });

  it("asks nothing when both are already on the watchlist", async () => {
    watchlist.mockResolvedValue(list(["dev:1"], ["medtronic minimed"]));
    renderOffer(DEVICE);
    const lines = await screen.findAllByText(/is on your watchlist/);
    expect(lines.map((l) => l.textContent)).toEqual([
      "MiniMed 780G is on your watchlist.",
      "Medtronic MiniMed is on your watchlist.",
    ]);
    expect(screen.queryByText(/Get a weekly e-mail/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
  });

  it("tells the user to remove a device first when the device list is full", async () => {
    watchlist.mockResolvedValue(list(many(20, "d")));
    renderOffer(DEVICE);
    const full = await screen.findByText(/the most it can hold/);
    expect(full).toHaveTextContent(
      "Your watchlist already has 20 devices, the most it can hold. To add MiniMed 780G, first remove one on the Watchlist page.",
    );
    expect(screen.queryByRole("button", { name: "Add MiniMed 780G" })).not.toBeInTheDocument();
    // The company list still has room.
    expect(screen.getByRole("button", { name: "Add Medtronic MiniMed (company)" })).toBeInTheDocument();
  });

  it("tells the user when the company list is full", async () => {
    watchlist.mockResolvedValue(list([], many(10, "c")));
    renderOffer(DEVICE);
    expect(await screen.findByText(/the most it can hold/)).toHaveTextContent(
      "Your watchlist already has 10 companies, the most it can hold. To add Medtronic MiniMed, first remove one on the Watchlist page.",
    );
    expect(screen.getByRole("button", { name: "Add MiniMed 780G" })).toBeInTheDocument();
  });

  it("does not save when the list filled up meanwhile (another tab)", async () => {
    watchlist.mockResolvedValueOnce(list(many(19, "d"))).mockResolvedValueOnce(list(many(20, "d")));
    renderOffer(DEVICE);
    await userEvent.click(await screen.findByRole("button", { name: "Add MiniMed 780G" }));
    expect(await screen.findByText(/the most it can hold/)).toBeInTheDocument();
    expect(saveWatchlist).not.toHaveBeenCalled();
  });

  it("shows the API's message when saving fails", async () => {
    watchlist.mockResolvedValue(list());
    saveWatchlist.mockRejectedValue(new ApiMessageError(503, "error", "Your watchlist can't be saved right now. Please try again."));
    renderOffer(DEVICE);
    await userEvent.click(await screen.findByRole("button", { name: "Add MiniMed 780G" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Your watchlist can't be saved right now.");
    expect(screen.getByRole("button", { name: "Add MiniMed 780G" })).toBeEnabled();
  });

  it("offers only the company on a company page", async () => {
    watchlist.mockResolvedValue(list());
    renderOffer({ entity: { entity_type: "manufacturer", entity_id: "acme" }, title: "ACME", watchable: true });
    expect(await screen.findByRole("button", { name: "Add ACME (company)" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^Add / })).toHaveLength(1);
  });

  it("offers only the device when its company has no page", async () => {
    watchlist.mockResolvedValue(list());
    renderOffer({ ...DEVICE, company: null });
    expect(await screen.findByRole("button", { name: "Add MiniMed 780G" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^Add / })).toHaveLength(1);
  });

  it("shows nothing on product-code pages, before a page has loaded, or off a page", () => {
    for (const page of [
      { entity: { entity_type: "product_code" as const, entity_id: "QFG" }, title: "QFG", watchable: true },
      { ...DEVICE, watchable: false },
      null,
    ]) {
      const { container, unmount } = renderOffer(page);
      expect(container.querySelector(".watch-offer")).toBeNull();
      unmount();
    }
    expect(watchlist).not.toHaveBeenCalled();
  });

  it("asks a visitor who is not logged in to log in", async () => {
    renderOffer(DEVICE, null);
    expect(screen.getByRole("link", { name: "Log in" })).toHaveAttribute("href", "/login");
    expect(screen.getByText(/to add/)).toHaveTextContent("Log in to add MiniMed 780G to your watchlist");
    expect(watchlist).not.toHaveBeenCalled();
  });

  it("'Not now' hides the offer for that page, also when the panel is opened again", async () => {
    watchlist.mockResolvedValue(list());
    renderOffer(DEVICE);
    await userEvent.click(await screen.findByRole("button", { name: "Not now" }));
    expect(screen.queryByText(/Get a weekly e-mail/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "toggle" }));
    await userEvent.click(screen.getByRole("button", { name: "toggle" }));
    await waitFor(() => expect(screen.queryByText(/Get a weekly e-mail/)).not.toBeInTheDocument());
    expect(watchlist).toHaveBeenCalledTimes(1);
  });
});
