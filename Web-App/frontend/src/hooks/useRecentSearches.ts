/**
 * The logged-in user's last searches, for the dropdown under the search box. These are the
 * searches a result was opened from (the ones the API keeps in the user's history).
 *
 * Read from GET /api/history once per login and kept in memory, keyed by the token: that call
 * counts against the visitor's request limit, and the search box is focused on every visit. A
 * search opened later is added here directly. Nothing for visitors who are not logged in, and
 * nothing is written to the browser's storage (handover §7).
 */
import { useCallback, useEffect, useReducer } from "react";
import { api } from "../api/client";

/** How many recent searches the dropdown shows. */
export const RECENT_SEARCHES = 5;
/** Entries read from the API: a few more than shown, as repeats are dropped. */
const FETCH_LIMIT = 10;

/** `loaded`: the API's list has been read for this token (searches can be added before that). */
let cache: { token: string; queries: string[]; loaded: boolean } | null = null;

/** Newest first, each search once (ignoring case and spaces), at most RECENT_SEARCHES. */
export function newestUnique(queries: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of queries) {
    const q = raw.trim();
    const key = q.toLowerCase();
    if (!q || seen.has(key)) continue;
    seen.add(key);
    out.push(q);
    if (out.length === RECENT_SEARCHES) break;
  }
  return out;
}

/** Drop the kept searches (after "Delete my history", and between tests). */
export function forgetRecentSearches(): void {
  cache = null;
}

export function useRecentSearches(token: string | null): { queries: string[]; add: (query: string) => void } {
  const [, rerender] = useReducer((n: number) => n + 1, 0);

  useEffect(() => {
    if (!token || (cache?.token === token && cache.loaded)) return;
    const ctrl = new AbortController();
    api
      .history({ signal: ctrl.signal, limit: FETCH_LIMIT })
      .then((data) => {
        // Keep searches opened while the call was running (they come first).
        const added = cache?.token === token ? cache.queries : [];
        cache = { token, queries: newestUnique([...added, ...data.searches.map((s) => s.query)]), loaded: true };
        rerender();
      })
      // No dropdown this time; it is tried again the next time the page opens.
      .catch(() => undefined);
    return () => ctrl.abort();
  }, [token]);

  const add = useCallback(
    (query: string) => {
      if (!token) return;
      const same = cache?.token === token ? cache : null;
      cache = { token, queries: newestUnique([query, ...(same?.queries ?? [])]), loaded: same?.loaded ?? false };
      rerender();
    },
    [token],
  );

  return { queries: token && cache?.token === token ? cache.queries : [], add };
}
