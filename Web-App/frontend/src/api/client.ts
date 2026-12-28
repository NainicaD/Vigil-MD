/**
 * The only module that talks to the API. Pages and components use `api` and never call
 * fetch themselves. The address comes from VITE_API_BASE_URL (default "/api"); nothing
 * else is ever contacted from the browser (handover §1).
 */
import { config, type AppConfig } from "../config";
import { getAuthToken } from "./authToken";
import { ApiMessageError, NotFoundError, ServiceUnavailableError } from "./errors";
import type { FilteredEntity, RecallPage } from "./export";
import type {
  AnswerContext,
  AnswerEntity,
  AnswerRequest,
  AnswerResponse,
  EntityKind,
  EntityResponse,
  HistoryResponse,
  PmaRecord,
  RecoveryCodeResponse,
  RegisterRequest,
  RegisterResponse,
  SearchResponse,
  Suggestion,
  TokenResponse,
  User,
  Watchlist,
} from "./types";

export interface CallOptions {
  /** Cancel the request (e.g. when a newer search starts or the page closes). */
  signal?: AbortSignal;
}

export { getAuthToken, setAuthToken } from "./authToken";

export interface Api {
  search(query: string, options?: CallOptions & { limit?: number }): Promise<SearchResponse>;
  entity(kind: EntityKind, entityId: string, options?: CallOptions): Promise<EntityResponse>;
  /** One FDA premarket approval (PMA), its supplements and the devices that cite it. */
  pma(pmaNumber: string, options?: CallOptions): Promise<PmaRecord>;
  answer(
    question: string,
    entity: AnswerEntity | null,
    options?: CallOptions & { context?: AnswerContext | null; about?: string | null; suggested?: boolean },
  ): Promise<AnswerResponse>;
  /** Starter questions; for a device page's entry, questions about it. */
  suggestions(entity: AnswerEntity | null, options?: CallOptions): Promise<{ suggestions: Suggestion[] }>;
  /** Recall finder and exports (api/export.ts builds the addresses). */
  recalls(filters: URLSearchParams, page: number, options?: CallOptions): Promise<RecallPage>;
  entityFiltered(kind: EntityKind, entityId: string, filters: URLSearchParams, options?: CallOptions): Promise<FilteredEntity>;
  download(path: string, options?: CallOptions): Promise<Blob>;
  /** Create an account. Does not log in. The reply carries the recovery code (shown once). */
  register(user: RegisterRequest, options?: CallOptions): Promise<RegisterResponse>;
  login(username: string, password: string, options?: CallOptions): Promise<TokenResponse>;
  /** The logged-in user, from a token returned by login. */
  me(token: string, options?: CallOptions): Promise<User>;
  /** The logged-in user's history (needs a token). */
  history(options?: CallOptions & { limit?: number }): Promise<HistoryResponse>;
  /** Save a search the logged-in user opened a result of. */
  recordSearch(query: string, options?: CallOptions): Promise<void>;
  /** Delete all of the logged-in user's history. */
  deleteHistory(options?: CallOptions): Promise<void>;
  /** Delete the logged-in user's account and history; needs the password again. */
  deleteAccount(password: string, options?: CallOptions): Promise<void>;
  /** Forgotten password: a new one with the recovery code (no login). Returns a new code. */
  resetPassword(username: string, recoveryCode: string, newPassword: string, options?: CallOptions): Promise<RecoveryCodeResponse>;
  /** A new recovery code for the logged-in user (the password again); the old one stops working. */
  newRecoveryCode(password: string, options?: CallOptions): Promise<RecoveryCodeResponse>;
  /** A new password for the logged-in user; returns a new token (other log-ins end). */
  changePassword(currentPassword: string, newPassword: string, options?: CallOptions): Promise<TokenResponse>;
  /** The logged-in user's watchlist (devices, companies, weekly e-mail status). */
  watchlist(options?: CallOptions): Promise<Watchlist>;
  /** Replace the watched devices and companies (entity ids). */
  saveWatchlist(devices: string[], companies: string[], options?: CallOptions): Promise<Watchlist>;
  /** Set the digest address; the API e-mails a confirmation link to it. */
  setWatchlistEmail(email: string, options?: CallOptions): Promise<Watchlist>;
  /** Remove the watchlist and the address. */
  deleteWatchlist(options?: CallOptions): Promise<void>;
  /** From the e-mailed links: no login needed. */
  confirmWatchlistEmail(token: string, options?: CallOptions): Promise<void>;
  unsubscribeWatchlist(token: string, options?: CallOptions): Promise<void>;
}

/** Shown when the API rejects a form without a message of its own (422). */
export const REGISTER_INVALID_MESSAGE = "Please check the form and try again.";
export const LOGIN_INVALID_MESSAGE = "Enter your username and password.";
export const RESET_INVALID_MESSAGE = "Please check the form and try again.";

/** Path for one entity. IDs contain ":" (dev:…) and spaces (manufacturer names). */
export function entityPath(kind: EntityKind, entityId: string): string {
  return `/entity/${encodeURIComponent(kind)}/${encodeURIComponent(entityId)}`;
}

type Fetch = typeof fetch;

export function createHttpApi(
  cfg: Pick<AppConfig, "apiBaseUrl" | "requestTimeoutMs"> & Partial<Pick<AppConfig, "downloadTimeoutMs">>,
  fetchFn: Fetch = fetch,
): Api {
  /** `messages`: text to show for an error status whose body carries no text of its own;
   *  `read`: how to read a successful body; `timeoutMs`: how long to wait. */
  async function request<T>(
    path: string,
    { messages, ...init }: RequestInit & CallOptions & { messages?: Record<number, string> },
    read: (res: Response) => Promise<unknown> = (res) => res.json(),
    timeoutMs: number = cfg.requestTimeoutMs,
  ): Promise<T> {
    const timeout = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      timeout.abort();
    }, timeoutMs);

    // Cancel when either the caller or the timeout says so.
    const caller = init.signal;
    const onCallerAbort = () => timeout.abort();
    if (caller) {
      if (caller.aborted) timeout.abort();
      else caller.addEventListener("abort", onCallerAbort, { once: true });
    }

    try {
      let res: Response;
      try {
        res = await fetchFn(`${cfg.apiBaseUrl}${path}`, {
          ...init,
          signal: timeout.signal,
          headers: {
            Accept: "application/json",
            ...(init.body ? { "Content-Type": "application/json" } : {}),
            ...(getAuthToken() ? { Authorization: `Bearer ${getAuthToken()}` } : {}),
            ...(init.headers as Record<string, string> | undefined),
          },
        });
      } catch (error) {
        if (timedOut) throw new ServiceUnavailableError("timeout", error);
        if (caller?.aborted) throw new DOMException("Aborted", "AbortError");
        throw new ServiceUnavailableError("network", error);
      }
      if (res.status === 404) throw new NotFoundError();
      if (!res.ok) {
        // The API sends {status, text} for errors it expects (rate limit, budget, data down).
        const body: unknown = await res.json().catch(() => null);
        if (timedOut) throw new ServiceUnavailableError("timeout");
        if (caller?.aborted) throw new DOMException("Aborted", "AbortError");
        if (body && typeof body === "object" && "text" in body && typeof body.text === "string" && body.text.trim()) {
          const status = "status" in body && typeof body.status === "string" ? body.status : null;
          throw new ApiMessageError(res.status, status, body.text);
        }
        const fallback = messages?.[res.status];
        if (fallback) throw new ApiMessageError(res.status, null, fallback);
        throw new ServiceUnavailableError("server");
      }
      if (res.status === 204) return undefined as T;
      try {
        return (await read(res)) as T;
      } catch (error) {
        if (timedOut) throw new ServiceUnavailableError("timeout", error);
        if (caller?.aborted) throw new DOMException("Aborted", "AbortError");
        throw new ServiceUnavailableError("server", error);
      }
    } finally {
      clearTimeout(timer);
      caller?.removeEventListener("abort", onCallerAbort);
    }
  }

  return {
    search(query, { signal, limit = 10 } = {}) {
      const params = new URLSearchParams({ q: query, limit: String(limit) });
      return request<SearchResponse>(`/search?${params}`, { method: "GET", signal });
    },
    entity(kind, entityId, { signal } = {}) {
      return request<EntityResponse>(entityPath(kind, entityId), { method: "GET", signal });
    },
    pma(pmaNumber, { signal } = {}) {
      return request<PmaRecord>(`/pma/${encodeURIComponent(pmaNumber)}`, { method: "GET", signal });
    },
    answer(question, entity, { signal, context, about, suggested } = {}) {
      // context, about and suggested only when set: without them the request is exactly as before.
      const body: AnswerRequest = {
        question,
        entity,
        ...(context ? { context } : {}),
        ...(about ? { about } : {}),
        ...(suggested ? { suggested } : {}),
      };
      return request<AnswerResponse>("/answer", { method: "POST", body: JSON.stringify(body), signal });
    },
    suggestions(entity, { signal } = {}) {
      const params = entity
        ? `?${new URLSearchParams({ entity_type: entity.entity_type, entity_id: entity.entity_id })}`
        : "";
      return request<{ suggestions: Suggestion[] }>(`/suggestions${params}`, { method: "GET", signal });
    },
    recalls(filters, page, { signal } = {}) {
      const params = new URLSearchParams(filters);
      params.set("page", String(page));
      return request<RecallPage>(`/recalls?${params}`, { method: "GET", signal });
    },
    entityFiltered(kind, entityId, filters, { signal } = {}) {
      return request<FilteredEntity>(`/export${entityPath(kind, entityId)}?format=json&${filters}`, { method: "GET", signal });
    },
    download(path, { signal } = {}) {
      // A large Excel file can take longer than other requests: wait as long as Cloud Run does.
      const timeoutMs = cfg.downloadTimeoutMs ?? cfg.requestTimeoutMs;
      return request<Blob>(path, { method: "GET", signal }, (res) => res.blob(), timeoutMs);
    },
    register(user, { signal } = {}) {
      return request<RegisterResponse>("/auth/register", {
        method: "POST", body: JSON.stringify(user), signal, messages: { 422: REGISTER_INVALID_MESSAGE },
      });
    },
    login(username, password, { signal } = {}) {
      // OAuth2 password flow: form fields, not JSON.
      return request<TokenResponse>("/auth/login", {
        method: "POST",
        body: new URLSearchParams({ username, password }).toString(),
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        signal,
        messages: { 422: LOGIN_INVALID_MESSAGE },
      });
    },
    me(token, { signal } = {}) {
      return request<User>("/auth/me", { method: "GET", headers: { Authorization: `Bearer ${token}` }, signal });
    },
    history({ signal, limit = 20 } = {}) {
      return request<HistoryResponse>(`/history?limit=${limit}`, { method: "GET", signal });
    },
    recordSearch(query, { signal } = {}) {
      return request<void>("/history/searches", { method: "POST", body: JSON.stringify({ query }), signal });
    },
    deleteHistory({ signal } = {}) {
      return request<void>("/history", { method: "DELETE", signal });
    },
    deleteAccount(password, { signal } = {}) {
      return request<void>("/auth/me", { method: "DELETE", body: JSON.stringify({ password }), signal });
    },
    resetPassword(username, recoveryCode, newPassword, { signal } = {}) {
      return request<RecoveryCodeResponse>("/auth/reset", {
        method: "POST",
        body: JSON.stringify({ username, recovery_code: recoveryCode, new_password: newPassword }),
        signal,
        messages: { 422: RESET_INVALID_MESSAGE },
      });
    },
    newRecoveryCode(password, { signal } = {}) {
      return request<RecoveryCodeResponse>("/auth/recovery-code", { method: "POST", body: JSON.stringify({ password }), signal });
    },
    changePassword(currentPassword, newPassword, { signal } = {}) {
      return request<TokenResponse>("/auth/password", {
        method: "POST",
        body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
        signal,
        messages: { 422: RESET_INVALID_MESSAGE },
      });
    },
    watchlist({ signal } = {}) {
      return request<Watchlist>("/watchlist", { method: "GET", signal });
    },
    saveWatchlist(devices, companies, { signal } = {}) {
      return request<Watchlist>("/watchlist", { method: "PUT", body: JSON.stringify({ devices, companies }), signal });
    },
    setWatchlistEmail(email, { signal } = {}) {
      return request<Watchlist>("/watchlist/email", { method: "POST", body: JSON.stringify({ email }), signal });
    },
    deleteWatchlist({ signal } = {}) {
      return request<void>("/watchlist", { method: "DELETE", signal });
    },
    async confirmWatchlistEmail(token, { signal } = {}) {
      await request<unknown>("/watchlist/confirm", { method: "POST", body: JSON.stringify({ token }), signal });
    },
    async unsubscribeWatchlist(token, { signal } = {}) {
      await request<unknown>("/watchlist/unsubscribe", { method: "POST", body: JSON.stringify({ token }), signal });
    },
  };
}

async function createApi(): Promise<Api> {
  // Read the setting directly (not via config) so Vite replaces it at build time and drops
  // the mock code and example data from a build with VITE_USE_MOCKS unset or false.
  if (import.meta.env.VITE_USE_MOCKS === "true") {
    const { createMockApi } = await import("../mocks/mockApi");
    return createMockApi();
  }
  return createHttpApi(config);
}

const apiPromise = createApi();

/** The app's API: the real one, or the mocks when VITE_USE_MOCKS=true. */
export const api: Api = {
  search: async (...args) => (await apiPromise).search(...args),
  entity: async (...args) => (await apiPromise).entity(...args),
  pma: async (...args) => (await apiPromise).pma(...args),
  answer: async (...args) => (await apiPromise).answer(...args),
  suggestions: async (...args) => (await apiPromise).suggestions(...args),
  recalls: async (...args) => (await apiPromise).recalls(...args),
  entityFiltered: async (...args) => (await apiPromise).entityFiltered(...args),
  download: async (...args) => (await apiPromise).download(...args),
  register: async (...args) => (await apiPromise).register(...args),
  login: async (...args) => (await apiPromise).login(...args),
  me: async (...args) => (await apiPromise).me(...args),
  history: async (...args) => (await apiPromise).history(...args),
  recordSearch: async (...args) => (await apiPromise).recordSearch(...args),
  deleteHistory: async (...args) => (await apiPromise).deleteHistory(...args),
  deleteAccount: async (...args) => (await apiPromise).deleteAccount(...args),
  resetPassword: async (...args) => (await apiPromise).resetPassword(...args),
  newRecoveryCode: async (...args) => (await apiPromise).newRecoveryCode(...args),
  changePassword: async (...args) => (await apiPromise).changePassword(...args),
  watchlist: async (...args) => (await apiPromise).watchlist(...args),
  saveWatchlist: async (...args) => (await apiPromise).saveWatchlist(...args),
  setWatchlistEmail: async (...args) => (await apiPromise).setWatchlistEmail(...args),
  deleteWatchlist: async (...args) => (await apiPromise).deleteWatchlist(...args),
  confirmWatchlistEmail: async (...args) => (await apiPromise).confirmWatchlistEmail(...args),
  unsubscribeWatchlist: async (...args) => (await apiPromise).unsubscribeWatchlist(...args),
};
