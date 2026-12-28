import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiMessageError } from "../api/errors";
import { AuthProvider } from "../auth/AuthProvider";
import { SIGNUP_PRIVACY } from "../auth/privacy";
import { ChatProvider } from "../chat/ChatProvider";
import { Layout } from "../components/Layout";
import { ForgotPasswordPage } from "./ForgotPasswordPage";
import { LOGIN_EMPTY_MESSAGE, LoginPage } from "./LoginPage";
import { RegisterPage } from "./RegisterPage";

const login = vi.fn();
const me = vi.fn();
const register = vi.fn();
vi.mock("../api/client", () => ({
  api: {
    login: (...args: unknown[]) => login(...args),
    me: (...args: unknown[]) => me(...args),
    register: (...args: unknown[]) => register(...args),
    resetPassword: vi.fn(),
  },
}));

const EMMA = { username: "emma", full_name: "Emma W" };
const CODE = "7KQ2-M9XD-4TRP-WB6H";

/** The real layout (header with the account area) around stand-in pages. */
function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthProvider>
        <ChatProvider>
          <Layout>
            <Routes>
              <Route path="/" element={<p>Search page</p>} />
              <Route path="/device/example" element={<p>Device page</p>} />
              <Route path="/login" element={<LoginPage />} />
              <Route path="/register" element={<RegisterPage />} />
              <Route path="/forgot-password" element={<ForgotPasswordPage />} />
            </Routes>
          </Layout>
        </ChatProvider>
      </AuthProvider>
    </MemoryRouter>,
  );
}

const field = (name: RegExp) => screen.getByLabelText(name);

async function fillLogin(username: string, password: string) {
  await userEvent.type(field(/^username$/i), username);
  await userEvent.type(field(/^password$/i), password);
  await userEvent.click(screen.getByRole("button", { name: /^log in$/i }));
}

beforeEach(() => {
  login.mockReset().mockResolvedValue({ access_token: "token-123", token_type: "bearer" });
  me.mockReset().mockResolvedValue(EMMA);
  register.mockReset().mockResolvedValue({ ...EMMA, recovery_code: CODE });
});

describe("LoginPage", () => {
  it("asks for both fields before calling the API", async () => {
    renderAt("/login");
    await userEvent.click(screen.getByRole("button", { name: /^log in$/i }));
    expect(screen.getByRole("alert")).toHaveTextContent(LOGIN_EMPTY_MESSAGE);
    expect(login).not.toHaveBeenCalled();
  });

  it("logs in, shows the user in the header, and logs out", async () => {
    renderAt("/login");
    await fillLogin("emma", "s3cret pass");
    expect(login).toHaveBeenCalledWith("emma", "s3cret pass");
    expect(me).toHaveBeenCalledWith("token-123");

    expect(await screen.findByText("Search page")).toBeInTheDocument();
    expect(screen.getByText(/signed in as/i)).toHaveTextContent("Signed in as Emma W");

    await userEvent.click(screen.getByRole("button", { name: /log out/i }));
    expect(screen.queryByText(/signed in as/i)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /^log in$/i })).toBeInTheDocument();
  });

  it("returns to the page the user was on", async () => {
    renderAt("/device/example");
    await userEvent.click(screen.getByRole("link", { name: /^log in$/i }));
    await fillLogin("emma", "s3cret pass");
    expect(await screen.findByText("Device page")).toBeInTheDocument();
  });

  it("shows the API's message and lets the user try again", async () => {
    login.mockRejectedValueOnce(new ApiMessageError(401, "unauthorized", "Wrong username or password."));
    renderAt("/login");
    await fillLogin("emma", "wrong");
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password.");
    expect(screen.getByRole("button", { name: /^log in$/i })).toBeEnabled();
    expect(me).not.toHaveBeenCalled();
  });

  it("links to the forgotten-password page", async () => {
    renderAt("/login");
    await userEvent.click(screen.getByRole("link", { name: /forgot password/i }));
    expect(await screen.findByRole("heading", { name: /forgot your password/i })).toBeInTheDocument();
  });

  it("can show the password", async () => {
    renderAt("/login");
    expect(field(/^password$/i)).toHaveAttribute("type", "password");
    await userEvent.click(screen.getByLabelText(/show password/i));
    expect(field(/^password$/i)).toHaveAttribute("type", "text");
  });

  it("hides the header's Log in link on the login page", () => {
    renderAt("/login");
    expect(screen.queryByRole("link", { name: /^log in$/i })).not.toBeInTheDocument();
  });
});

describe("RegisterPage", () => {
  it("ticks off the username rules while typing", async () => {
    renderAt("/register");
    const rules = () => screen.getByRole("list", { name: "Username rules" });
    const rule = (name: RegExp) => within(rules()).getByText(name).closest("li")!;
    expect(rule(/3 to 20 characters/)).toHaveTextContent("(not yet)");
    expect(rule(/only letters/i)).toHaveTextContent("(not yet)");
    expect(field(/^username$/i)).toHaveAttribute("aria-describedby", expect.stringContaining("register-username-hint"));

    await userEvent.type(field(/^username$/i), "em");
    expect(rule(/3 to 20 characters/)).toHaveTextContent("(not yet)");
    expect(rule(/only letters/i)).toHaveTextContent("(done)");

    await userEvent.type(field(/^username$/i), " a");
    expect(rule(/3 to 20 characters/)).toHaveTextContent("(done)");
    expect(rule(/only letters/i)).toHaveTextContent("(not yet)"); // a space

    await userEvent.type(field(/^username$/i), "{Backspace}{Backspace}ma");
    expect(rule(/3 to 20 characters/)).toHaveClass("met");
    expect(rule(/only letters/i)).toHaveClass("met");
  });

  it("drops the username error once the username is fixed", async () => {
    renderAt("/register");
    await userEvent.type(field(/^username$/i), "no spaces");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(screen.getByText(/usernames are 3 to 20/i)).toBeInTheDocument();
    await userEvent.clear(field(/^username$/i));
    await userEvent.type(field(/^username$/i), "nospaces");
    expect(screen.queryByText(/usernames are 3 to 20/i)).toBeNull();
    expect(field(/^username$/i)).not.toHaveAttribute("aria-invalid");
  });

  it("checks the form before calling the API and focuses the first problem", async () => {
    renderAt("/register");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(screen.getByText("Enter a username.")).toBeInTheDocument();
    expect(screen.getByText("Enter a password.")).toBeInTheDocument();
    expect(field(/^username$/i)).toHaveAttribute("aria-invalid", "true");
    expect(field(/^username$/i)).toHaveFocus();
    expect(register).not.toHaveBeenCalled();
  });

  it("rejects a bad username, a short password and passwords that don't match", async () => {
    renderAt("/register");
    await userEvent.type(field(/^username$/i), "no spaces");
    await userEvent.type(field(/^password$/i), "short");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(screen.getByText(/usernames are 3 to 20/i)).toBeInTheDocument();
    expect(screen.getByText(/at least 8 characters/i, { selector: ".field-error" })).toBeInTheDocument();

    await userEvent.clear(field(/^username$/i));
    await userEvent.type(field(/^username$/i), "emma");
    await userEvent.clear(field(/^password$/i));
    await userEvent.type(field(/^password$/i), "s3cret pass");
    await userEvent.type(field(/confirm password/i), "different pass");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(screen.getByText("The passwords don't match.")).toBeInTheDocument();
    expect(register).not.toHaveBeenCalled();
  });

  it("creates the account, logs in and goes home", async () => {
    renderAt("/register");
    await userEvent.type(field(/^username$/i), "emma");
    await userEvent.type(field(/full name/i), "Emma W");
    await userEvent.type(field(/^password$/i), "s3cret pass");
    await userEvent.type(field(/confirm password/i), "s3cret pass");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => expect(register).toHaveBeenCalledWith({ username: "emma", password: "s3cret pass", full_name: "Emma W" }));
    expect(login).toHaveBeenCalledWith("emma", "s3cret pass");
    // First the recovery code, once; going on needs "I have saved it".
    expect(await screen.findByRole("heading", { name: "Save your recovery code" })).toHaveFocus();
    expect(screen.getByLabelText("Your recovery code")).toHaveTextContent(CODE);
    expect(screen.getByText(/only way back into your account/i)).toBeInTheDocument();
    const go = screen.getByRole("button", { name: /^continue$/i });
    expect(go).toBeDisabled();
    await userEvent.click(screen.getByLabelText(/i have saved my recovery code/i));
    await userEvent.click(go);
    expect(await screen.findByText("Search page")).toBeInTheDocument();
    expect(screen.getByText(/signed in as/i)).toHaveTextContent("Emma W");
  });

  it("says the account was created when the log-in after sign-up fails, instead of an error", async () => {
    login.mockRejectedValueOnce(new ApiMessageError(429, "rate_limited", "Too many log-in attempts in a minute."));
    renderAt("/register");
    await userEvent.type(field(/^username$/i), "emma");
    await userEvent.type(field(/^password$/i), "s3cret pass");
    await userEvent.type(field(/confirm password/i), "s3cret pass");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));

    // The code is still shown first: the account exists and has one.
    expect(await screen.findByLabelText("Your recovery code")).toHaveTextContent(CODE);
    await userEvent.click(screen.getByLabelText(/i have saved my recovery code/i));
    await userEvent.click(screen.getByRole("button", { name: /continue to log in/i }));
    expect(await screen.findByRole("status")).toHaveTextContent("Your account was created. Please log in.");
    expect(screen.queryByText(/too many log-in attempts/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /create account/i })).not.toBeInTheDocument(); // no retry → no 409
    await userEvent.click(within(screen.getByRole("status")).getByRole("link", { name: /^log in$/i }));
    expect(await screen.findByRole("button", { name: /^log in$/i })).toBeInTheDocument();
  });

  it("sends no full name when it is left empty", async () => {
    renderAt("/register");
    await userEvent.type(field(/^username$/i), "emma");
    await userEvent.type(field(/^password$/i), "s3cret pass");
    await userEvent.type(field(/confirm password/i), "s3cret pass");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));
    await waitFor(() => expect(register).toHaveBeenCalledWith({ username: "emma", password: "s3cret pass", full_name: null }));
  });

  it("shows the API's message when the username is taken", async () => {
    register.mockRejectedValueOnce(new ApiMessageError(409, "conflict", "That username is taken."));
    renderAt("/register");
    await userEvent.type(field(/^username$/i), "emma");
    await userEvent.type(field(/^password$/i), "s3cret pass");
    await userEvent.type(field(/confirm password/i), "s3cret pass");
    await userEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That username is taken.");
    expect(login).not.toHaveBeenCalled();
  });

  it("says before sign-up what an account keeps", () => {
    renderAt("/register");
    expect(screen.getByText(SIGNUP_PRIVACY)).toBeInTheDocument();
    expect(SIGNUP_PRIVACY).toMatch(/15 days/);   // the bucket's lifecycle rule (Deployment/README.md)
    expect(SIGNUP_PRIVACY).toMatch(/questions/); // says before sign-up that questions are saved
  });

  it("links to the login page", async () => {
    renderAt("/register");
    await userEvent.click(screen.getByRole("link", { name: /^log in$/i }));
    expect(screen.getByRole("heading", { name: /^log in$/i })).toBeInTheDocument();
  });
});
