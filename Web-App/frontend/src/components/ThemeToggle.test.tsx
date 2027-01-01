/* eslint-disable no-restricted-globals -- tests of the light/dark choice in sessionStorage */
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { THEME_KEY, applySavedTheme } from "../lib/themeStore";
import { ThemeToggle } from "./ThemeToggle";

/** Pretends the computer is set to dark (true) or light (false). */
function systemDark(dark: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: dark && query.includes("dark"),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
}

const theme = () => document.documentElement.dataset.theme;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
  localStorage.clear();
  delete document.documentElement.dataset.theme;
});

describe("ThemeToggle", () => {
  it("starts with the computer's light setting and switches to dark and back", async () => {
    systemDark(false);
    render(<ThemeToggle />);
    expect(theme()).toBeUndefined(); // nothing forced until the visitor chooses

    await userEvent.click(screen.getByRole("button", { name: "Switch to dark mode" }));
    expect(theme()).toBe("dark");

    await userEvent.click(screen.getByRole("button", { name: "Switch to light mode" }));
    expect(theme()).toBe("light");
  });

  it("starts with the computer's dark setting and offers light", async () => {
    systemDark(true);
    render(<ThemeToggle />);
    await userEvent.click(screen.getByRole("button", { name: "Switch to light mode" }));
    expect(theme()).toBe("light");
  });

  it("works where the browser cannot report a setting", () => {
    vi.stubGlobal("matchMedia", undefined);
    render(<ThemeToggle />);
    expect(screen.getByRole("button", { name: "Switch to dark mode" })).toBeInTheDocument();
  });

  it("remembers the choice for this tab only: one word in sessionStorage, nothing in localStorage", async () => {
    systemDark(true);
    render(<ThemeToggle />);
    await userEvent.click(screen.getByRole("button", { name: "Switch to light mode" }));
    expect(sessionStorage.getItem(THEME_KEY)).toBe("light");
    expect(sessionStorage.length).toBe(1);
    expect(localStorage.length).toBe(0);
  });

  it("keeps light mode after a reload on a computer set to dark", () => {
    systemDark(true);
    sessionStorage.setItem(THEME_KEY, "light");
    applySavedTheme(); // what main.tsx does before the page is drawn
    expect(theme()).toBe("light");
    render(<ThemeToggle />);
    expect(theme()).toBe("light");
    expect(screen.getByRole("button", { name: "Switch to dark mode" })).toBeInTheDocument();
  });

  it("ignores anything else stored under the key", () => {
    systemDark(false);
    sessionStorage.setItem(THEME_KEY, "<script>");
    applySavedTheme();
    render(<ThemeToggle />);
    expect(theme()).toBeUndefined();
  });

  it("still switches when the browser blocks storage", async () => {
    systemDark(false);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    render(<ThemeToggle />);
    await userEvent.click(screen.getByRole("button", { name: "Switch to dark mode" }));
    expect(theme()).toBe("dark");
  });

  it("lets go of the choice on the page when removed", async () => {
    systemDark(false);
    const { unmount } = render(<ThemeToggle />);
    await userEvent.click(screen.getByRole("button", { name: "Switch to dark mode" }));
    unmount();
    expect(theme()).toBeUndefined();
  });
});
