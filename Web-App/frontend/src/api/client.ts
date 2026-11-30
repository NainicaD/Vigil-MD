/**
 * The only module that talks to the API. Pages and components use `api` and never call
 * fetch themselves. The address comes from VITE_API_BASE_URL (default "/api"); nothing
 * else is ever contacted from the browser (handover §1).
 */
import { config, type AppConfig } from "../config";
import { getAuthToken } from "./authToken";
import { ApiMessageError, NotFoundError, ServiceUnavailableError } from "./errors";
import type {
  AnswerEntity,
  AnswerRequest,
  AnswerResponse,
  EntityKind,
  EntityResponse,
  HistoryResponse,
  RegisterRequest,
  SearchResponse,
  TokenResponse,
  User,
} from "./types";

export interface CallOptions {
  /** Cancel the request (e.g. when a newer search starts or the page closes). */
  signal?: AbortSignal;
}

export { getAuthToken, setAuthToken } from "./authToken";

export interface Api {
  search(query: string, options?: CallOptions & { limit?: number }): Promise<SearchResponse>;
  entity(kind: EntityKind, entityId: string, options?: CallOptions): Promise<EntityResponse>;
  answer(
    question: string,
    entity: AnswerEntity | null,
    options?: CallOptions & { about?: string | null },
  ): Promise<AnswerResponse>;
  /** Create an account. Does not log in. */
  register(user: RegisterRequest, options?: CallOptions): Promise<User>;
  login(username: string, password: string, options?: CallOptions): Promise<TokenResponse>;
  /** The logged-in user, from a token returned by login. */
  me(token: string, options?: CallOptions): Promise<User>;
  /** The logged-in user's history (needs a token). */
  history(options?: CallOptions & { limit?: number }): Promise<HistoryResponse>;
  /** Save a search the logged-in user opened a result of. */
  recordSearch(query: string, options?: CallOptions): Promise<void>;
}

/** Shown when the API rejects a form without a message of its own (422). */
export const REGISTER_INVALID_MESSAGE = "Please check the form and try again.";
export const LOGIN_INVALID_MESSAGE = "Enter your username and password.";

/** Path for one entity. IDs contain ":" (dev:…) and spaces (manufacturer names). */
export function entityPath(kind: EntityKind, entityId: string): string {
  return `/entity/${encodeURIComponent(kind)}/${encodeURIComponent(entityId)}`;
}

type Fetch = typeof fetch;

export function createHttpApi(cfg: Pick<AppConfig, "apiBaseUrl" | "requestTimeoutMs">, fetchFn: Fetch = fetch): Api {
  /** `messages`: text to show for an error status whose body carries no text of its own. */
  async function request<T>(
    path: string,
    { messages, ...init }: RequestInit & CallOptions & { messages?: Record<number, string> },
  ): Promise<T> {
    const timeout = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      timeout.abort();
    }, cfg.requestTimeoutMs);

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
        return (await res.json()) as T;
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
    answer(question, entity, { signal, about } = {}) {
      const body: AnswerRequest = about ? { question, entity, about } : { question, entity };
      return request<AnswerResponse>("/answer", { method: "POST", body: JSON.stringify(body), signal });
    },
    register(user, { signal } = {}) {
      return request<User>("/auth/register", {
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
  answer: async (...args) => (await apiPromise).answer(...args),
  register: async (...args) => (await apiPromise).register(...args),
  login: async (...args) => (await apiPromise).login(...args),
  me: async (...args) => (await apiPromise).me(...args),
  history: async (...args) => (await apiPromise).history(...args),
  recordSearch: async (...args) => (await apiPromise).recordSearch(...args),
};
