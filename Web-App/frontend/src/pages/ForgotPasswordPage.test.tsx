/* eslint-disable no-restricted-globals -- clears the log-in session between tests (sessionStorage) */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiMessageError } from "../api/errors";
import { AuthProvider } from "../auth/AuthProvider";
import { ForgotPasswordPage } from "./ForgotPasswordPage";

const resetPassword = vi.fn();
vi.mock("../api/client", () => ({
  api: {
    resetPassword: (...a: unknown[]) => resetPassword(...a),
    me: vi.fn(),
    login: vi.fn(),
  },
}));

const NEW_CODE = "ABCD-EFGH-JKMN-PQRS";

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/forgot-password"]}>
      <AuthProvider>
        <Routes>
          <Route path="/forgot-password" element={<ForgotPasswordPage />} />
          <Route path="/login" element={<p>Log-in page</p>} />
          <Route path="/register" element={<p>Sign-up page</p>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>,
  );
}

interface Fill {
  username?: string;
  code?: string;
  password?: string;
  confirm?: string;
}

async function fill({ username = "emma", code = "7kq2 m9xd 4trp wb6h", password = "a new password", confirm }: Fill = {}) {
  confirm ??= password;
  if (username) await userEvent.type(screen.getByLabelText(/^username$/i), username);
  if (code) await userEvent.type(screen.getByLabelText(/^recovery code$/i), code);
  if (password) await userEvent.type(screen.getByLabelText(/^new password$/i), password);
  if (confirm) await userEvent.type(screen.getByLabelText(/^confirm new password$/i), confirm);
  await userEvent.click(screen.getByRole("button", { name: /^change password$/i }));
}

beforeEach(() => {
  sessionStorage.clear();
  resetPassword.mockReset().mockResolvedValue({ recovery_code: NEW_CODE });
});

describe("ForgotPasswordPage", () => {
  it("checks the form before calling the API and focuses the first problem", async () => {
    renderPage();
    await fill({ username: "", code: "", password: "short", confirm: "short" });
    expect(resetPassword).not.toHaveBeenCalled();
    expect(screen.getByText("Enter your username.")).toBeInTheDocument();
    expect(screen.getByText("Enter your recovery code.")).toBeInTheDocument();
    expect(screen.getByText(/at least 8 characters/i, { selector: ".field-error" })).toBeInTheDocument();
    expect(screen.getByLabelText(/^username$/i)).toHaveFocus();
  });

  it("resets the password, shows the new code once, then goes to log in", async () => {
    renderPage();
    await fill();
    await waitFor(() => expect(resetPassword).toHaveBeenCalledWith("emma", "7kq2 m9xd 4trp wb6h", "a new password"));
    expect(await screen.findByLabelText("Your recovery code")).toHaveTextContent(NEW_CODE);
    expect(screen.getByText(/old recovery code no longer works/i)).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText(/i have saved my recovery code/i));
    await userEvent.click(screen.getByRole("button", { name: /continue to log in/i }));
    expect(await screen.findByText("Log-in page")).toBeInTheDocument();
  });

  it("shows the API's message for a wrong username or code, and keeps the form", async () => {
    resetPassword.mockRejectedValueOnce(new ApiMessageError(401, "unauthorized", "Wrong username or recovery code."));
    renderPage();
    await fill();
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or recovery code.");
    expect(screen.getByRole("button", { name: /^change password$/i })).toBeEnabled();
  });

  it("says what to do without a code", async () => {
    renderPage();
    expect(screen.getByRole("heading", { name: /no recovery code/i })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: /create a new account/i }));
    expect(await screen.findByText("Sign-up page")).toBeInTheDocument();
  });
});
