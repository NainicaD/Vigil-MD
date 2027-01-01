/**
 * Mock mode (VITE_USE_MOCKS=true): the same interface as the real API, answered from the
 * JSON files in this folder. The placeholder files use FICTIONAL devices and the chatbot's
 * own fixed texts; replace them with the real example responses when they arrive.
 *
 *   search.json         GET /api/search (hits are filtered by the words typed)
 *   entities/*.json     GET /api/entity/<kind>/<id>, matched on entity.type + entity.id inside
 *                       each file, so file names do not matter
 *   answers/*.json      POST /api/answer, picked by keywords (MOCK_QUESTIONS below)
 *   pma.json            GET /api/pma/<number>, and the PMAs of a search (matched on the words)
 *   (in memory)         /api/auth/* and /api/history: accounts and history last until the
 *                       page is reloaded. One example account exists: MOCK_USER below.
 *
 * Small delays imitate the real API so the loading states can be seen.
 */
import { getAuthToken } from "../api/authToken";
import type { Api, CallOptions } from "../api/client";
import { ApiMessageError, NotFoundError, ServiceUnavailableError } from "../api/errors";
import type {
  AnswerEntity,
  AnswerResponse,
  EntityResponse,
  HistoryResponse,
  PmaRecord,
  SearchResponse,
  User,
  WatchedItem,
  Watchlist,
} from "../api/types";
import { mockFile, mockFilteredEntity, mockPageSourceSummary, mockRecallPage, mockSearchSummary } from "./mockRecalls";

/** The example account in mock mode. */
export const MOCK_USER = { username: "demo", password: "password123", full_name: "Demo User" };

const searchFile = import.meta.glob<SearchResponse>("./search.json", { eager: true, import: "default" });
const entityFiles = import.meta.glob<EntityResponse>("./entities/*.json", { eager: true, import: "default" });
const answerFiles = import.meta.glob<AnswerResponse>("./answers/*.json", { eager: true, import: "default" });

const pmaFile = import.meta.glob<{ records: PmaRecord[] }>("./pma.json", { eager: true, import: "default" });
const PMAS: PmaRecord[] = Object.values(pmaFile)[0]?.records ?? [];

const SEARCH: SearchResponse = Object.values(searchFile)[0] ?? { query: "", hits: [] };

const ENTITIES = new Map<string, EntityResponse>(
  Object.values(entityFiles).map((e) => [`${e.entity.type}|${e.entity.id}`, e]),
);

/** answers/<name>.json -> <name> */
const ANSWERS = new Map<string, AnswerResponse>(
  Object.entries(answerFiles).map(([path, a]) => [path.replace(/^.*\/(.+)\.json$/, "$1"), a]),
);

/**
 * Questions to try in mock mode, in the order the keywords are checked. Shown in the README;
 * the first rule whose words all appear in the question wins.
 */
export const MOCK_QUESTIONS: { answer: string; words: string[][]; example: string }[] = [
  { answer: "network failure", words: [["mock offline"]], example: "mock offline" },
  { answer: "error", words: [["mock error"]], example: "mock error" },
  { answer: "budget", words: [["mock budget"]], example: "mock budget" },
  { answer: "help", words: [["help"], ["what can you do"]], example: "What can you do?" },
  { answer: "scope", words: [["poem"], ["weather"], ["joke"]], example: "Write me a poem" },
  {
    answer: "answered-with-refusal",
    words: [["should i", "acmeair"], ["should i", "cpap"]],
    example: "Any deaths for the AcmeAir CPAP? Should I stop using it?",
  },
  { answer: "refused", words: [["should i"], ["is it safe"]], example: "Should I stop using it?" },
  // The assistant's answers from the search index (rankings, recall counts, a comparison table),
  // before the general rules below that would catch their words (" vs ", "insulin", "recall").
  { answer: "ranking", words: [["most death"]], example: "Which insulin pumps had the most deaths in 2025?" },
  { answer: "ranking-recalls", words: [["class i recalls since"]], example: "Top 3 manufacturers by Class I recalls since 2022" },
  { answer: "ranking-years", words: [["year had the most"]], example: "What year had the most device recalls?" },
  { answer: "recall-list-device", words: [["sleepbox"]], example: "Which SleepBox recalls were Class I?" },
  { answer: "recall-list", words: [["how many class i recalls"]], example: "How many Class I recalls were there in 2025?" },
  { answer: "pma", words: [["p000001"]], example: "What is P000001?" },
  { answer: "compare-table", words: [["compare deaths"]], example: "Compare deaths for the DreamStation vs the AirSense 10" },
  { answer: "answered-compare", words: [[" vs "], ["compare"]], example: "AcmeAir vs Acme Infusion vs nebulizer vs ZZZ" },
  { answer: "ambiguous", words: [["acme pump"]], example: "How many reports for acme pumps?" },
  { answer: "answered-long", words: [["glucosense"], ["insulin"]], example: "What do reports say about the GlucoSense insulin system?" },
  { answer: "answered-no-reports", words: [["infusion"]], example: "Was the Acme Infusion Pump recalled?" },
  { answer: "not_found", words: [["xyz"]], example: "Recalls for xyz" },
  { answer: "answered", words: [["acmeair"], ["acme air"], ["cpap"]], example: "Was the AcmeAir CPAP recalled, and why?" },
  {
    answer: "need_device",
    words: [["recall"], ["death"], ["injur"], ["report"], ["problem"], ["malfunction"]],
    example: "How many deaths were reported?",
  },
];

/** Answer for a question about a known entity (device page or an "ambiguous" choice). */
const ANSWER_FOR_ENTITY: Record<string, string> = {
  "dev:000000acme01": "answered",
  "dev:000000acme02": "answered-no-reports",
  "dev:000000acme03": "answered-long",
};

export function pickMockAnswer(question: string, entity: AnswerEntity | null): string {
  const q = ` ${question.toLowerCase()} `;
  if (q.includes("mock offline")) return "network failure";
  if (entity) {
    const base = ANSWER_FOR_ENTITY[entity.entity_id] ?? "answered";
    return base === "answered" && q.includes("should i") ? "answered-with-refusal" : base;
  }
  for (const rule of MOCK_QUESTIONS) {
    if (rule.words.some((all) => all.every((w) => q.includes(w)))) return rule.answer;
  }
  return "unclear";
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new DOMException("Aborted", "AbortError"));
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      },
      { once: true },
    );
  });
}

const copy = <T>(value: T): T => structuredClone(value);

export interface MockDelays {
  search: number;
  entity: number;
  answer: number;
  auth?: number;
}

/** A token shaped like a JWT (header.payload.signature) so the app can read its expiry. */
function mockToken(username: string): string {
  const payload = btoa(JSON.stringify({ sub: username, exp: Math.floor(Date.now() / 1000) + 3600 }));
  return `mock.${payload}.signature`;
}

/** A recovery code shaped like the API's (16 characters in groups of 4, no 0/O, 1/I/L). */
function mockRecoveryCode(): string {
  const alphabet = "23456789ABCDEFGHJKMNPQRSTUVWXYZ";
  const raw = Array.from({ length: 16 }, () => alphabet[Math.floor(Math.random() * alphabet.length)]).join("");
  return raw.match(/.{4}/g)?.join("-") ?? raw;
}

const normalizeCode = (code: string) => code.replace(/[\s-]/g, "").toUpperCase();

function tokenSubject(token: string): string | null {
  try {
    const sub: unknown = JSON.parse(atob(token.split(".")[1] ?? "")).sub;
    return typeof sub === "string" ? sub : null;
  } catch {
    return null;
  }
}

export function createMockApi(
  delays: MockDelays = { search: 200, entity: 300, answer: 1200, auth: 400 },
  /** The logged-in user's token, as the real API gets it in the Authorization header. */
  currentToken: () => string | null = getAuthToken,
): Api {
  const authDelay = delays.auth ?? 0;
  // History per lower-case username, newest first, as the API returns it.
  const histories = new Map<string, HistoryResponse>();
  const now = () => new Date().toISOString().replace(/\.\d+Z$/, "+00:00");
  /** The history of the logged-in user, or null when nobody is logged in. */
  const mine = (): HistoryResponse | null => {
    const token = currentToken();
    const sub = token ? tokenSubject(token) : null;
    if (!sub || !users.has(sub.toLowerCase())) return null;
    const key = sub.toLowerCase();
    if (!histories.has(key)) histories.set(key, { chat: [], views: [], searches: [] });
    return histories.get(key) ?? null;
  };
  // Keyed by lower-case username: names are unique regardless of case, as in the API.
  // code: the account's recovery code ("" for one made before codes, like the demo account).
  const users = new Map<string, { user: User; password: string; code: string }>([
    [MOCK_USER.username, { user: { username: MOCK_USER.username, full_name: MOCK_USER.full_name }, password: MOCK_USER.password, code: "" }],
  ]);
  const loggedOut = () => new ApiMessageError(401, "unauthorized", "Please log in again.");
  // Watchlists per lower-case username. Mock mode sends no e-mail: an address is "pending" until
  // confirmWatchlistEmail is called with "mock-token-<username>".
  const watchlists = new Map<string, Watchlist>();
  const myWatchlist = (): Watchlist | null => {
    const token = currentToken();
    const key = (token ? tokenSubject(token) : null)?.toLowerCase();
    if (!key || !users.has(key)) return null;
    if (!watchlists.has(key)) {
      watchlists.set(key, { devices: [], companies: [], email: null, pending_email: null, status: "none", limits: { devices: 20, companies: 10 } });
    }
    return watchlists.get(key) ?? null;
  };
  const watchedItems = (ids: string[], kind: string, max: number): WatchedItem[] => {
    const unique = [...new Set(ids)];
    if (unique.length > max) throw new ApiMessageError(422, "bad_request", "Please check the form and try again.");
    return unique.map((id) => {
      const hit = SEARCH.hits.find((h) => h.kind === kind && h.entity_id === id);
      if (!hit) throw new ApiMessageError(422, "bad_request", `Unknown ${kind === "device" ? "device" : "company"}: ${id}`);
      return { entity_id: id, title: hit.title, subtitle: hit.subtitle };
    });
  };

  return {
    async register({ username, password, full_name }, { signal } = {}) {
      await sleep(authDelay, signal);
      const key = username.toLowerCase();
      if (users.has(key)) throw new ApiMessageError(409, "conflict", "That username is taken.");
      const user: User = { username, full_name: full_name || null };
      const code = mockRecoveryCode();
      users.set(key, { user, password, code });
      return { ...copy(user), recovery_code: code };
    },

    async login(username, password, { signal } = {}) {
      await sleep(authDelay, signal);
      const found = users.get(username.toLowerCase());
      if (!found || found.password !== password) {
        throw new ApiMessageError(401, "unauthorized", "Wrong username or password.");
      }
      return { access_token: mockToken(found.user.username), token_type: "bearer" };
    },

    async me(token, { signal } = {}) {
      await sleep(authDelay, signal);
      const sub = tokenSubject(token);
      const found = sub ? users.get(sub.toLowerCase()) : undefined;
      if (!found) throw loggedOut();
      return { ...copy(found.user), has_recovery_code: !!found.code };
    },

    async search(query, { signal, limit = 10 }: CallOptions & { limit?: number } = {}) {
      await sleep(delays.search, signal);
      const words = query.toLowerCase().split(/\s+/).filter(Boolean);
      const hits = SEARCH.hits.filter((h) => {
        const hay = [h.title, h.subtitle, h.entity_id, ...(h.product_codes ?? [])].join(" ").toLowerCase();
        return words.every((w) => hay.includes(w));
      });
      // Each hit's recall and enforcement counts from its mock page, when there is one.
      const shown = copy(hits.slice(0, limit)).map((h) => {
        const page = ENTITIES.get(`${h.kind}|${h.entity_id}`);
        const s = page ? mockPageSourceSummary(page, false) : null;
        return { ...h, recalls: s?.recalls ?? 0, enforcement: s?.enforcement ?? 0 };
      });
      const pma = PMAS.map((r) => r.pma).filter((p) => {
        const hay = [p.pma_number, p.device_name, p.generic_name, p.applicant].join(" ").toLowerCase();
        return words.every((w) => hay.includes(w));
      });
      return { query, hits: shown, summary: mockSearchSummary(shown), pma: copy(pma) };
    },

    async pma(pmaNumber, { signal } = {}) {
      await sleep(delays.entity, signal);
      const found = PMAS.find((r) => r.pma.pma_number === pmaNumber.trim().toUpperCase());
      if (!found) throw new NotFoundError();
      return copy(found);
    },

    async entity(kind, entityId, { signal } = {}) {
      await sleep(delays.entity, signal);
      const found = ENTITIES.get(`${kind}|${entityId}`);
      if (!found) throw new NotFoundError();
      if (found.entity.found !== false) {
        mine()?.views.unshift({
          kind, entity_id: entityId, title: found.entity.title ?? null,
          subtitle: found.entity.subtitle ?? null, created_at: now(),
        });
      }
      return { ...copy(found), source_summary: mockPageSourceSummary(found, false) };
    },

    async suggestions(entity, { signal } = {}) {
      await sleep(delays.search, signal);
      const about = entity ? { entity_type: entity.entity_type, entity_id: entity.entity_id } : null;
      return {
        suggestions: entity
          ? [
              { text: "How many reports does it have?", entity: about },
              { text: "What problems are reported?", entity: about },
              { text: "Has it been recalled?", entity: about },
            ]
          : MOCK_QUESTIONS.filter((q) =>
              ["answered", "ranking", "recall-list", "compare-table", "help"].includes(q.answer),
            ).map((q) => ({
              text: q.example,
              entity: null,
            })),
      };
    },

    async answer(question, entity, { signal, about } = {}) {
      await sleep(delays.answer, signal);
      const name = pickMockAnswer(question, entity);
      if (name === "network failure") throw new ServiceUnavailableError("network");
      const found = ANSWERS.get(name) ?? ANSWERS.get("unclear");
      if (!found) throw new ServiceUnavailableError("server");
      mine()?.chat.unshift({ question, entity, about: about ?? null, answer: copy(found), created_at: now() });
      return copy(found);
    },

    async history({ signal, limit = 20 } = {}) {
      await sleep(authDelay, signal);
      const h = mine();
      if (!h) throw loggedOut();
      return copy({ chat: h.chat.slice(0, limit), views: h.views.slice(0, limit), searches: h.searches.slice(0, limit) });
    },

    async recordSearch(query, { signal } = {}) {
      await sleep(0, signal);
      const h = mine();
      if (!h) throw loggedOut();
      h.searches.unshift({ query: query.trim(), created_at: now() });
    },

    async deleteHistory({ signal } = {}) {
      await sleep(authDelay, signal);
      const h = mine();
      if (!h) throw loggedOut();
      h.chat = [];
      h.views = [];
      h.searches = [];
    },

    async deleteAccount(password, { signal } = {}) {
      await sleep(authDelay, signal);
      const token = currentToken();
      const key = (token ? tokenSubject(token) : null)?.toLowerCase();
      const found = key ? users.get(key) : undefined;
      if (!key || !found) throw loggedOut();
      if (found.password !== password) throw new ApiMessageError(401, "unauthorized", "Wrong password.");
      histories.delete(key);
      watchlists.delete(key);
      users.delete(key);
    },

    async resetPassword(username, recoveryCode, newPassword, { signal } = {}) {
      await sleep(authDelay, signal);
      const found = users.get(username.trim().toLowerCase());
      if (!found || !found.code || normalizeCode(found.code) !== normalizeCode(recoveryCode)) {
        throw new ApiMessageError(401, "unauthorized", "Wrong username or recovery code.");
      }
      found.password = newPassword;
      found.code = mockRecoveryCode();
      return { recovery_code: found.code };
    },

    async newRecoveryCode(password, { signal } = {}) {
      await sleep(authDelay, signal);
      const token = currentToken();
      const found = users.get((token ? tokenSubject(token) : null)?.toLowerCase() ?? "");
      if (!found) throw loggedOut();
      if (found.password !== password) throw new ApiMessageError(401, "unauthorized", "Wrong password.");
      found.code = mockRecoveryCode();
      return { recovery_code: found.code };
    },

    async changePassword(currentPassword, newPassword, { signal } = {}) {
      await sleep(authDelay, signal);
      const token = currentToken();
      const found = users.get((token ? tokenSubject(token) : null)?.toLowerCase() ?? "");
      if (!found) throw loggedOut();
      if (found.password !== currentPassword) throw new ApiMessageError(401, "unauthorized", "Wrong password.");
      found.password = newPassword;
      return { access_token: mockToken(found.user.username), token_type: "bearer" };
    },

    async watchlist({ signal } = {}) {
      await sleep(authDelay, signal);
      const w = myWatchlist();
      if (!w) throw loggedOut();
      return copy(w);
    },

    async saveWatchlist(devices, companies, { signal } = {}) {
      await sleep(authDelay, signal);
      const w = myWatchlist();
      if (!w) throw loggedOut();
      w.devices = watchedItems(devices, "device", w.limits.devices);
      w.companies = watchedItems(companies, "manufacturer", w.limits.companies);
      return copy(w);
    },

    async setWatchlistEmail(email, { signal } = {}) {
      await sleep(authDelay, signal);
      const w = myWatchlist();
      if (!w) throw loggedOut();
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())) {
        throw new ApiMessageError(422, "bad_request", "Please enter a valid e-mail address.");
      }
      // As the API: the confirmed address stays until a new one is confirmed; entering the
      // confirmed address again cancels a pending change.
      const address = email.trim();
      w.pending_email = w.email && w.email.toLowerCase() === address.toLowerCase() ? null : address;
      w.status = w.email ? "active" : "pending";
      return copy(w);
    },

    async deleteWatchlist({ signal } = {}) {
      await sleep(authDelay, signal);
      const token = currentToken();
      const key = (token ? tokenSubject(token) : null)?.toLowerCase();
      if (!key || !users.has(key)) throw loggedOut();
      watchlists.delete(key);
    },

    async confirmWatchlistEmail(token, { signal } = {}) {
      await sleep(authDelay, signal);
      const w = watchlists.get(token.replace(/^mock-token-/, "").toLowerCase());
      if (!w || !w.pending_email) throw new ApiMessageError(400, "bad_request", "This link is not valid any more.");
      w.email = w.pending_email;
      w.pending_email = null;
      w.status = "active";
    },

    async unsubscribeWatchlist(token, { signal } = {}) {
      await sleep(authDelay, signal);
      const w = watchlists.get(token.replace(/^mock-token-/, "").toLowerCase());
      if (!w || !w.email) throw new ApiMessageError(400, "bad_request", "This link is not valid any more.");
      w.email = null;
      w.pending_email = null;
      w.status = "none";
    },

    // Recall finder and exports (mockRecalls.ts): example rows and a placeholder file.
    async recalls(filters, page, { signal } = {}) {
      await sleep(delays.search, signal);
      return mockRecallPage(filters, page);
    },

    async entityFiltered(kind, entityId, filters, { signal } = {}) {
      await sleep(delays.entity, signal);
      const found = ENTITIES.get(`${kind}|${entityId}`);
      if (!found) throw new NotFoundError();
      return mockFilteredEntity(copy(found), filters);
    },

    async download(path, { signal } = {}) {
      await sleep(delays.entity, signal);
      return mockFile(path);
    },
  };
}
