/**
 * The logged-in user's token, sent with every API request so the API can keep that user's
 * history. Set by the auth store on login and cleared on logout; memory only (§7).
 * Its own module so the mock API can read it without importing the client.
 */
let authToken: string | null = null;

export function setAuthToken(token: string | null): void {
  authToken = token;
}

export function getAuthToken(): string | null {
  return authToken;
}
