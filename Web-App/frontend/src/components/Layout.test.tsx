import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthProvider";
import { ChatProvider } from "../chat/ChatProvider";
import { Layout } from "./Layout";

vi.mock("../api/client", () => ({ api: new Proxy({}, { get: () => vi.fn() }) }));

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <ChatProvider>
          <Layout>
            <Routes>
              <Route path="/" element={<h1>Search page</h1>} />
              <Route path="/recalls" element={<h1>Recalls page</h1>} />
            </Routes>
          </Layout>
        </ChatProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

const menuButton = () => screen.getByRole("button", { name: "Menu" });
const app = () => document.querySelector(".app")!;

describe("Layout phone menu", () => {
  it("starts closed and opens with the Menu button", async () => {
    renderAt("/");
    expect(menuButton()).toHaveAttribute("aria-expanded", "false");
    expect(menuButton()).toHaveAttribute("aria-controls", "sidebar");
    expect(app()).not.toHaveClass("nav-open");

    await userEvent.click(menuButton());
    expect(menuButton()).toHaveAttribute("aria-expanded", "true");
    expect(app()).toHaveClass("nav-open");
  });

  it("closes with the close button", async () => {
    renderAt("/");
    await userEvent.click(menuButton());
    await userEvent.click(screen.getByRole("button", { name: "Close menu" }));
    expect(menuButton()).toHaveAttribute("aria-expanded", "false");
    expect(app()).not.toHaveClass("nav-open");
  });

  it("closes when a link takes you to another page", async () => {
    renderAt("/");
    await userEvent.click(menuButton());
    await userEvent.click(screen.getByRole("link", { name: "Recalls" }));
    expect(await screen.findByRole("heading", { name: "Recalls page" })).toBeInTheDocument();
    expect(menuButton()).toHaveAttribute("aria-expanded", "false");
    expect(app()).not.toHaveClass("nav-open");
  });

  it("shows History and Watchlist only to someone logged in", () => {
    renderAt("/");
    expect(screen.getByRole("link", { name: "Search" })).toHaveAttribute("href", "/");
    expect(screen.getByRole("link", { name: "Recalls" })).toHaveAttribute("href", "/recalls");
    expect(screen.queryByRole("link", { name: "History" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Watchlist" })).toBeNull();
  });
});
