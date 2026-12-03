import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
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

  it("stores nothing in the browser (handover §7) and lets go of the choice when removed", async () => {
    systemDark(false);
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const { unmount } = render(<ThemeToggle />);
    await userEvent.click(screen.getByRole("button", { name: "Switch to dark mode" }));
    expect(setItem).not.toHaveBeenCalled();
    unmount();
    expect(theme()).toBeUndefined();
    setItem.mockRestore();
  });
});
