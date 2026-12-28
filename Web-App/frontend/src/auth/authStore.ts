/**
 * Who is logged in. The session (token and user) is kept in this tab's sessionStorage, so a
 * reload keeps you logged in; closing the tab ends it (unless the browser restores tabs), and the
 * token's expiry (60 min) always does.
 * Nothing goes to localStorage, cookies or the console. The trade-off against the earlier
 * memory-only token (handover §7): a script running on the page could read the token while it
 * is valid. ISSUES.md lists an HttpOnly cookie as the stronger option.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { setAuthToken } from "../api/authToken";
import { api } from "../api/client";
import { ServiceUnavailableError } from "../api/errors";
import type { RegisterRequest, User } from "../api/types";

export interface AuthController {
  user: User | null;
  token: string | null;
  /** Rejects with the API's error (wrong password, rate limit…); show failureMessage(error). */
  login: (username: string, password: string) => Promise<void>;
  /** Creates the account, then logs in with it; resolves with the recovery code (shown once).
   * Rejects with AccountCreatedError (carrying the code) when the account was made but the
   * log-in failed (rate limit, network): retrying would say "taken". */
  register: (request: RegisterRequest) => Promise<string>;
  /** Deletes the account and its history (the password again), runs onDeleted, then logs out.
   * onDeleted runs first so the page can show "deleted" before it sees no user. */
  deleteAccount: (password: string, onDeleted?: () => void) => Promise<void>;
  /** A new password (the current one again). This tab stays logged in with the new token the
   * API returns; every other log-in of the account ends. */
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
  /** A new recovery code (the password again); resolves with it. The old code stops working. */
  newRecoveryCode: (password: string) => Promise<string>;
  logout: () => void;
}

export class AccountCreatedError extends Error {
  /** The new account's recovery code, still to be shown to the user. */
  readonly recoveryCode: string;

  constructor(recoveryCode: string) {
    super("Your account was created. Please log in.");
    this.name = "AccountCreatedError";
    this.recoveryCode = recoveryCode;
  }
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

type Session = { user: User; token: string };

/** The sessionStorage key of the saved session (this tab only). */
export const SESSION_KEY = "vigil-md-session";

/** This tab's sessionStorage, here only for the log-in session (token and user), never
 * questions (the lint rule's exception, handover §7; the other is the light/dark choice in
 * lib/themeStore.ts). */
// eslint-disable-next-line no-restricted-globals -- the log-in session only
const tabStorage = (): Storage => sessionStorage;

/** The saved session, if there is one whose token has not expired; anything else is removed.
 * Storage can be blocked (private windows, settings): then nothing is saved, as before. */
export function readSavedSession(now = Date.now()): Session | null {
  let raw: string | null;
  try {
    raw = tabStorage().getItem(SESSION_KEY);
  } catch {
    return null; // blocked storage: not logged in
  }
  if (!raw) return null;
  try {
    const saved: unknown = JSON.parse(raw);
    if (saved && typeof saved === "object" && "token" in saved && "user" in saved) {
      const { token, user } = saved as { token: unknown; user: unknown };
      const expiry = typeof token === "string" ? tokenExpiry(token) : null;
      const hasName = !!user && typeof user === "object" && typeof (user as User).username === "string";
      if (expiry !== null && expiry > now && hasName) return { token: token as string, user: user as User };
    }
  } catch {
    /* not JSON: removed below */
  }
  saveSession(null); // expired or unusable
  return null;
}

function saveSession(session: Session | null): void {
  try {
    if (session) tabStorage().setItem(SESSION_KEY, JSON.stringify(session));
    else tabStorage().removeItem(SESSION_KEY);
  } catch {
    /* blocked storage: the session lives in memory only */
  }
}

export function useAuthController(): AuthController {
  // Restored before the first render, so pages that need a log-in do not flash "log in". The
  // token goes to the API client at once: a page's effects (History fetches on mount) run
  // before this hook's effects.
  const [restored] = useState(() => {
    const saved = readSavedSession();
    if (saved) setAuthToken(saved.token);
    return saved;
  });
  const [session, setSession] = useState<Session | null>(restored);

  const logout = useCallback(() => setSession(null), []);

  useEffect(() => saveSession(session), [session]);

  // A restored token is checked once with the API: rejected (expired early, account deleted)
  // means logged out; a network failure keeps the session until the token expires.
  useEffect(() => {
    if (!restored) return;
    const ctrl = new AbortController();
    api
      .me(restored.token, { signal: ctrl.signal })
      .then((user) => setSession((s) => (s?.token === restored.token ? { user, token: s.token } : s)))
      .catch((error: unknown) => {
        if (ctrl.signal.aborted) return;
        if (error instanceof ServiceUnavailableError && error.reason !== "server") return;
        setSession((s) => (s?.token === restored.token ? null : s));
      });
    return () => ctrl.abort();
  }, [restored]);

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
      const { recovery_code: code } = await api.register(request);
      try {
        await login(request.username, request.password);
      } catch {
        throw new AccountCreatedError(code);
      }
      return code;
    },
    [login],
  );

  const deleteAccount = useCallback(async (password: string, onDeleted?: () => void) => {
    await api.deleteAccount(password);
    onDeleted?.();
    setSession(null);
  }, []);

  const changePassword = useCallback(async (currentPassword: string, newPassword: string) => {
    const { access_token: token } = await api.changePassword(currentPassword, newPassword);
    setAuthToken(token); // at once: the old token no longer works
    setSession((s) => (s ? { user: s.user, token } : s));
  }, []);

  const newRecoveryCode = useCallback(async (password: string) => {
    const { recovery_code: code } = await api.newRecoveryCode(password);
    setSession((s) => (s ? { ...s, user: { ...s.user, has_recovery_code: true } } : s));
    return code;
  }, []);

  return useMemo(
    () => ({
      user: session?.user ?? null,
      token: session?.token ?? null,
      login,
      register,
      deleteAccount,
      changePassword,
      newRecoveryCode,
      logout,
    }),
    [session, login, register, deleteAccount, changePassword, newRecoveryCode, logout],
  );
}
