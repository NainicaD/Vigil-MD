import type { EntityKind } from "./api/types";

/** Page addresses. Entity ids contain ":" and spaces, so they are encoded. */
export const paths = {
  search: (query?: string) => (query ? `/?q=${encodeURIComponent(query)}` : "/"),
  device: (kind: EntityKind, entityId: string) =>
    `/device/${encodeURIComponent(kind)}/${encodeURIComponent(entityId)}`,
  recalls: () => "/recalls",
  pma: (pmaNumber: string) => `/pma/${encodeURIComponent(pmaNumber)}`,
  login: () => "/login",
  history: () => "/history",
  watchlist: () => "/watchlist",
  register: () => "/register",
  forgotPassword: () => "/forgot-password",
};

/** Router state the "Log in" link passes, so the user comes back to the page they were on. */
export interface ReturnState {
  from?: string;
}

/**
 * Where to go after logging in: the page in the router state if it is one of this site's own
 * pages (not another site, not the login pages themselves), else the search page.
 */
export function returnPath(state: unknown): string {
  const from = state && typeof state === "object" && "from" in state ? state.from : null;
  if (typeof from !== "string" || !from.startsWith("/") || from.startsWith("//") || from.includes("\\")) {
    return paths.search();
  }
  const page = from.split(/[?#]/)[0];
  return page === paths.login() || page === paths.register() || page === paths.forgotPassword() ? paths.search() : from;
}
