/**
 * Who is logged in. The token is kept in memory only, like the chat: nothing is written to
 * localStorage, cookies or the console (handover §7). Reloading the page logs you out, and
 * the session ends by itself when the token expires.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { setAuthToken } from "../api/authToken";
import { api } from "../api/client";
import type { RegisterRequest, User } from "../api/types";

export interface AuthController {
  user: User | null;
  token: string | null;
  /** Rejects with the API's error (wrong password, rate limit…); show failureMessage(error). */
  login: (username: string, password: string) => Promise<void>;
  /** Creates the account, then logs in with it. */
  register: (request: RegisterRequest) => Promise<void>;
  /** Deletes the account and its history (the password again), then logs out. */
  deleteAccount: (password: string) => Promise<void>;
  logout: () => void;
}

export const AuthContext = createContext<AuthController | null>(null);

/** The auth controller, or null outside <AuthProvider> (for parts that work either way). */
export function useMaybeAuth(): AuthController | null {
  return useContext(AuthContext);
}

export function useAuth(): AuthController {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

/** When a JWT expires (ms since 1970), or null if it can't be read. Not a signature check. */
export function tokenExpiry(token: string): number | null {
  try {
    const part = (token.split(".")[1] ?? "").replace(/-/g, "+").replace(/_/g, "/");
    const exp: unknown = JSON.parse(atob(part)).exp;
    return typeof exp === "number" ? exp * 1000 : null;
  } catch {
    return null;
  }
}

/** setTimeout's longest delay (about 24.8 days). */
const MAX_TIMER_MS = 2 ** 31 - 1;

export function useAuthController(): AuthController {
  const [session, setSession] = useState<{ user: User; token: string } | null>(null);

  const logout = useCallback(() => setSession(null), []);

  // Every API call carries the token while logged in, so the API can keep the user's history.
  useEffect(() => {
    setAuthToken(session?.token ?? null);
    return () => setAuthToken(null);
  }, [session]);

  // End the session when the token expires.
  useEffect(() => {
    const expiry = session ? tokenExpiry(session.token) : null;
    if (expiry === null) return;
    const timer = setTimeout(() => setSession(null), Math.min(Math.max(expiry - Date.now(), 0), MAX_TIMER_MS));
    return () => clearTimeout(timer);
  }, [session]);

  const login = useCallback(async (username: string, password: string) => {
    const { access_token: token } = await api.login(username, password);
    const user = await api.me(token);
    setSession({ user, token });
  }, []);

  const register = useCallback(
    async (request: RegisterRequest) => {
      await api.register(request);
      await login(request.username, request.password);
    },
    [login],
  );

  const deleteAccount = useCallback(async (password: string) => {
    await api.deleteAccount(password);
    setSession(null);
  }, []);

  return useMemo(
    () => ({ user: session?.user ?? null, token: session?.token ?? null, login, register, deleteAccount, logout }),
    [session, login, register, deleteAccount, logout],
  );
}
