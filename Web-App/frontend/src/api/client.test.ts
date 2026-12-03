import { afterEach, describe, expect, it, vi } from "vitest";
import { LOGIN_INVALID_MESSAGE, REGISTER_INVALID_MESSAGE, createHttpApi, entityPath, setAuthToken } from "./client";
import {
  ApiMessageError,
  NotFoundError,
  SERVICE_UNAVAILABLE_MESSAGE,
  ServiceUnavailableError,
  failureMessage,
  isAbortError,
} from "./errors";

const cfg = { apiBaseUrl: "/api", requestTimeoutMs: 30_000 };

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("request shapes (handover §2)", () => {
  it("search: GET /api/search?q=…&limit=10", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ query: "dream station", hits: [] }));
    await createHttpApi(cfg, fetchFn).search("dream station");
    const [url, init] = fetchFn.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/search?q=dream+station&limit=10");
    expect(init.method).toBe("GET");
  });

  it("entity: encodes ':' in device ids and spaces in manufacturer ids", () => {
    expect(entityPath("device", "dev:f0cdc15b4d63")).toBe("/entity/device/dev%3Af0cdc15b4d63");
    expect(entityPath("manufacturer", "example medical")).toBe("/entity/manufacturer/example%20medical");
  });

  it("answer: POST /api/answer with {question, entity}", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ status: "help", text: "", sections: [] }));
    const api = createHttpApi(cfg, fetchFn);
    await api.answer("Any recalls?", { entity_type: "device", entity_id: "dev:abc" });
    await api.answer("Any recalls?", null);
    const bodies = fetchFn.mock.calls.map((c) => JSON.parse((c as unknown as [string, RequestInit])[1].body as string));
    expect(bodies[0]).toEqual({ question: "Any recalls?", entity: { entity_type: "device", entity_id: "dev:abc" } });
    expect(bodies[1]).toEqual({ question: "Any recalls?", entity: null });
    expect((fetchFn.mock.calls[0] as unknown as [string])[0]).toBe("/api/answer");
  });

  it("answer: adds context only when there is one", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ status: "answered", text: "", sections: [] }));
    const api = createHttpApi(cfg, fetchFn);
    const context = { previous_question: "any deaths?", previous_status: "need_device", entity: null };
    await api.answer("DreamStation", null, { context });
    await api.answer("DreamStation", null, { context: null });
    const bodies = fetchFn.mock.calls.map((c) => JSON.parse((c as unknown as [string, RequestInit])[1].body as string));
    expect(bodies[0]).toEqual({ question: "DreamStation", entity: null, context });
    expect(bodies[1]).toEqual({ question: "DreamStation", entity: null });
  });

  it("uses VITE_API_BASE_URL as the prefix", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ query: "x", hits: [] }));
    await createHttpApi({ ...cfg, apiBaseUrl: "https://api.example.org/v1" }, fetchFn).search("x");
    expect((fetchFn.mock.calls[0] as unknown as [string])[0]).toBe("https://api.example.org/v1/search?q=x&limit=10");
  });
});

describe("failures (handover §5)", () => {
  it("network failure -> 'Can't reach the service, please try again.'", async () => {
    const fetchFn = vi.fn(async () => {
      throw new TypeError("Failed to fetch");
    });
    const error = await createHttpApi(cfg, fetchFn).answer("q", null).catch((e) => e);
    expect(error).toBeInstanceOf(ServiceUnavailableError);
    expect(error.message).toBe(SERVICE_UNAVAILABLE_MESSAGE);
  });

  it("server error (5xx) -> the same message", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ detail: "boom" }, 502));
    const error = await createHttpApi(cfg, fetchFn).answer("q", null).catch((e) => e);
    expect(error).toBeInstanceOf(ServiceUnavailableError);
  });

  it.each([
    [429, "rate_limited", "Too many questions in a minute. Please wait a moment and try again."],
    [413, "budget", "That question needs more data than I can read for one question."],
    [503, "error", "I can't reach the FDA data right now. Please try again in a few minutes."],
  ])("%i with {status, text} from the API -> ApiMessageError with that text", async (code, status, text) => {
    const fetchFn = vi.fn(async () => jsonResponse({ status, text }, code));
    const error = await createHttpApi(cfg, fetchFn).answer("q", null).catch((e) => e);
    expect(error).toBeInstanceOf(ApiMessageError);
    expect(failureMessage(error)).toBe(text);
    expect((error as ApiMessageError).status).toBe(status);
  });

  it("an error without text (e.g. FastAPI's validation detail) -> the service message", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ detail: [{ msg: "too long" }] }, 422));
    const error = await createHttpApi(cfg, fetchFn).answer("q", null).catch((e) => e);
    expect(error).toBeInstanceOf(ServiceUnavailableError);
    expect(failureMessage(error)).toBe(SERVICE_UNAVAILABLE_MESSAGE);
  });

  it("404 -> NotFoundError", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({}, 404));
    await expect(createHttpApi(cfg, fetchFn).entity("device", "dev:gone")).rejects.toBeInstanceOf(NotFoundError);
  });

  it("no answer within 30 s -> timeout with the same message", async () => {
    vi.useFakeTimers();
    const fetchFn = vi.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
        }),
    );
    const pending = createHttpApi(cfg, fetchFn as unknown as typeof fetch).answer("q", null).catch((e) => e);
    await vi.advanceTimersByTimeAsync(29_999);
    expect(fetchFn).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(1);
    const error = await pending;
    expect(error).toBeInstanceOf(ServiceUnavailableError);
    expect((error as ServiceUnavailableError).reason).toBe("timeout");
  });

  it("a download waits 60 s, not the 30 s of other requests", async () => {
    vi.useFakeTimers();
    const fetchFn = vi.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
        }),
    );
    const api = createHttpApi({ ...cfg, downloadTimeoutMs: 60_000 }, fetchFn as unknown as typeof fetch);
    let settled = false;
    const pending = api.download("/export/recalls?format=xlsx").catch((e) => e).finally(() => (settled = true));
    await vi.advanceTimersByTimeAsync(59_999);
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    const error = await pending;
    expect(error).toBeInstanceOf(ServiceUnavailableError);
    expect((error as ServiceUnavailableError).reason).toBe("timeout");
  });

  it("cancelled by the app -> AbortError, not the service message", async () => {
    const fetchFn = vi.fn(
      (_url: string, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")));
        }),
    );
    const ctrl = new AbortController();
    const pending = createHttpApi(cfg, fetchFn as unknown as typeof fetch)
      .search("dre", { signal: ctrl.signal })
      .catch((e) => e);
    ctrl.abort();
    expect(isAbortError(await pending)).toBe(true);
  });
});

describe("accounts (/api/auth, api/auth.py)", () => {
  const call = (fetchFn: ReturnType<typeof vi.fn>) => fetchFn.mock.calls[0] as unknown as [string, RequestInit];
  const headers = (init: RequestInit) => init.headers as Record<string, string>;

  it("register: POST JSON to /api/auth/register", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ username: "emma", full_name: null }, 201));
    await createHttpApi(cfg, fetchFn).register({ username: "emma", password: "s3cret pass", full_name: null });
    const [url, init] = call(fetchFn);
    expect(url).toBe("/api/auth/register");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ username: "emma", password: "s3cret pass", full_name: null });
    expect(headers(init)["Content-Type"]).toBe("application/json");
  });

  it("login: POST form fields, not JSON", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ access_token: "t", token_type: "bearer" }));
    const token = await createHttpApi(cfg, fetchFn).login("emma", "p@ss word&x=1");
    expect(token.access_token).toBe("t");
    const [url, init] = call(fetchFn);
    expect(url).toBe("/api/auth/login");
    expect(headers(init)["Content-Type"]).toBe("application/x-www-form-urlencoded");
    expect(Object.fromEntries(new URLSearchParams(init.body as string))).toEqual({ username: "emma", password: "p@ss word&x=1" });
  });

  it("me: sends the token as a bearer header", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ username: "emma", full_name: null }));
    await createHttpApi(cfg, fetchFn).me("abc.def.ghi");
    const [url, init] = call(fetchFn);
    expect(url).toBe("/api/auth/me");
    expect(headers(init).Authorization).toBe("Bearer abc.def.ghi");
  });

  it("shows the API's own text for 401 and 409", async () => {
    const api = createHttpApi(cfg, vi.fn(async () => jsonResponse({ status: "unauthorized", text: "Wrong username or password." }, 401)));
    await expect(api.login("emma", "x")).rejects.toMatchObject({ httpStatus: 401, text: "Wrong username or password." });
    const api2 = createHttpApi(cfg, vi.fn(async () => jsonResponse({ status: "conflict", text: "That username is taken." }, 409)));
    await expect(api2.register({ username: "emma", password: "s3cret pass" })).rejects.toBeInstanceOf(ApiMessageError);
  });

  it("gives a form message for FastAPI's 422, which has no text of its own", async () => {
    const reject = () => vi.fn(async () => jsonResponse({ detail: [{ loc: ["body", "username"], msg: "too short" }] }, 422));
    await expect(createHttpApi(cfg, reject()).register({ username: "e", password: "x" })).rejects.toMatchObject({ text: REGISTER_INVALID_MESSAGE });
    await expect(createHttpApi(cfg, reject()).login("", "")).rejects.toMatchObject({ text: LOGIN_INVALID_MESSAGE });
  });

  it("other calls still treat a 422 without text as the service being down", async () => {
    const api = createHttpApi(cfg, vi.fn(async () => jsonResponse({ detail: [] }, 422)));
    await expect(api.answer("x", null)).rejects.toBeInstanceOf(ServiceUnavailableError);
  });
});

describe("history and the login token (/api/history)", () => {
  afterEach(() => setAuthToken(null));
  const init = (fetchFn: ReturnType<typeof vi.fn>, n = 0) => fetchFn.mock.calls[n] as unknown as [string, RequestInit];

  it("sends no token while logged out", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ status: "help", text: "", sections: [] }));
    await createHttpApi(cfg, fetchFn).answer("hi", null);
    expect((init(fetchFn)[1].headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("sends the token with every call while logged in", async () => {
    setAuthToken("abc.def.ghi");
    const fetchFn = vi.fn(async () => jsonResponse({ status: "help", text: "", sections: [] }));
    const api = createHttpApi(cfg, fetchFn);
    await api.answer("hi", null);
    await api.search("acme");
    for (const n of [0, 1]) {
      expect((init(fetchFn, n)[1].headers as Record<string, string>).Authorization).toBe("Bearer abc.def.ghi");
    }
  });

  it("answer sends the page title as about, only when there is one", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ status: "help", text: "", sections: [] }));
    const api = createHttpApi(cfg, fetchFn);
    await api.answer("hi", { entity_type: "device", entity_id: "dev:1" }, { about: "AcmeAir" });
    await api.answer("hi", null);
    expect(JSON.parse(init(fetchFn, 0)[1].body as string).about).toBe("AcmeAir");
    expect(JSON.parse(init(fetchFn, 1)[1].body as string)).not.toHaveProperty("about");
  });

  it("history: GET /api/history?limit=20", async () => {
    const fetchFn = vi.fn(async () => jsonResponse({ chat: [], views: [], searches: [] }));
    await createHttpApi(cfg, fetchFn).history();
    expect(init(fetchFn)[0]).toBe("/api/history?limit=20");
  });

  it("recordSearch: POST /api/history/searches and accepts 204 with no body", async () => {
    const fetchFn = vi.fn(async () => new Response(null, { status: 204 }));
    await expect(createHttpApi(cfg, fetchFn).recordSearch("acme")).resolves.toBeUndefined();
    const [url, req] = init(fetchFn);
    expect(url).toBe("/api/history/searches");
    expect(JSON.parse(req.body as string)).toEqual({ query: "acme" });
  });
});
