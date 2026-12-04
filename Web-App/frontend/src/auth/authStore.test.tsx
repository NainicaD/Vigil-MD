/* eslint-disable no-restricted-globals -- tests of the log-in session in sessionStorage */
import { act, render, renderHook, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getAuthToken, setAuthToken } from "../api/authToken";
import { api } from "../api/client";
import { ApiMessageError, ServiceUnavailableError } from "../api/errors";
import { SESSION_KEY, readSavedSession, useAuthController } from "./authStore";

/** A token whose payload says it expires `seconds` from now (no signature: tokenExpiry does not check one). */
function jwt(seconds: number): string {
  const payload = btoa(JSON.stringify({ sub: "emma", exp: Math.floor(Date.now() / 1000) + seconds }));
  return `header.${payload.replace(/=+$/, "")}.signature`;
}

const EMMA = { username: "emma", full_name: null };
const TOKEN = jwt(3600);

vi.mock("../api/client", () => ({
  api: {
    login: vi.fn(),
    me: vi.fn(),
    deleteAccount: vi.fn().mockResolvedValue(undefined),
  },
}));

beforeEach(() => {
  sessionStorage.clear();
  vi.mocked(api.login).mockResolvedValue({ access_token: TOKEN, token_type: "bearer" });
  vi.mocked(api.me).mockReset().mockResolvedValue(EMMA);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useAuthController", () => {
  it("runs onDeleted while the user is still logged in, then logs out", async () => {
    const { result } = renderHook(() => useAuthController());
    await act(() => result.current.login("emma", "s3cret pass"));
    expect(result.current.user?.username).toBe("emma");

    let userWhenDeleted: unknown = "not called";
    const latest = result;
    await act(() => result.current.deleteAccount("s3cret pass", () => (userWhenDeleted = latest.current.user)));
    expect(userWhenDeleted).toEqual(EMMA); // the page can show "deleted" first
    expect(result.current.user).toBeNull();
    expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
  });

  it("keeps the user logged in after a reload, from the first render", async () => {
    const first = renderHook(() => useAuthController());
    await act(() => first.result.current.login("emma", "s3cret pass"));
    first.unmount();

    setAuthToken(null);
    const reloaded = renderHook(() => useAuthController());
    expect(reloaded.result.current.user).toEqual(EMMA); // no "log in" flash
    expect(reloaded.result.current.token).toBe(TOKEN);
    await waitFor(() => expect(api.me).toHaveBeenLastCalledWith(TOKEN, expect.anything()));
    expect(reloaded.result.current.user).toEqual(EMMA);
  });

  it("gives the restored token to the API client before any page's effect runs", async () => {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify({ user: EMMA, token: TOKEN }));
    setAuthToken(null);
    let tokenSeenByPage: string | null = "not run";
    function Page() {
      const auth = useAuthController();
      return <Child ready={!!auth.user} />;
    }
    function Child({ ready }: { ready: boolean }) {
      useEffect(() => {
        if (ready) tokenSeenByPage = getAuthToken(); // like HistoryPage fetching on mount
      }, [ready]);
      return null;
    }
    render(<Page />);
    expect(tokenSeenByPage).toBe(TOKEN);
    await waitFor(() => expect(api.me).toHaveBeenCalled());
  });

  it("forgets the session on log-out", async () => {
    const { result } = renderHook(() => useAuthController());
    await act(() => result.current.login("emma", "s3cret pass"));
    expect(sessionStorage.getItem(SESSION_KEY)).not.toBeNull();
    act(() => result.current.logout());
    expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
    expect(renderHook(() => useAuthController()).result.current.user).toBeNull();
  });

  it("does not restore an expired token, and removes it", () => {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify({ user: EMMA, token: jwt(-5) }));
    const { result } = renderHook(() => useAuthController());
    expect(result.current.user).toBeNull();
    expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
    expect(api.me).not.toHaveBeenCalled();
  });

  it("ignores saved data that is not a session", () => {
    for (const raw of ["not json", JSON.stringify({ token: TOKEN }), JSON.stringify({ user: EMMA, token: "x" })]) {
      sessionStorage.setItem(SESSION_KEY, raw);
      expect(readSavedSession()).toBeNull();
      expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
    }
  });

  it("logs out when the API rejects the restored token (account deleted, token no longer valid)", async () => {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify({ user: EMMA, token: TOKEN }));
    // what the client throws for the API's 401 {status: "unauthorized", text} (api/app.py http_error)
    vi.mocked(api.me).mockRejectedValue(new ApiMessageError(401, "unauthorized", "Please log in again."));
    const { result } = renderHook(() => useAuthController());
    expect(result.current.user).toEqual(EMMA);
    await waitFor(() => expect(result.current.user).toBeNull());
    expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
  });

  it("keeps the restored session when the network is down", async () => {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify({ user: EMMA, token: TOKEN }));
    vi.mocked(api.me).mockRejectedValue(new ServiceUnavailableError("network"));
    const { result } = renderHook(() => useAuthController());
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    await act(async () => {});
    expect(result.current.user).toEqual(EMMA);
    expect(sessionStorage.getItem(SESSION_KEY)).not.toBeNull();
  });

  it("still logs in when the browser blocks storage (nothing saved, as before)", async () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    const { result } = renderHook(() => useAuthController());
    expect(result.current.user).toBeNull();
    await act(() => result.current.login("emma", "s3cret pass"));
    expect(result.current.user).toEqual(EMMA);
  });
});
