/**
 * The visitor's light/dark choice, remembered for this tab only (sessionStorage), so a reload
 * keeps it and closing the tab forgets it. It holds one word, "light" or "dark", nothing about
 * the person or their questions (the lint rule's second exception, handover §7).
 * Storage can be blocked (private windows, settings): then the choice lives in memory only.
 */
export type Theme = "light" | "dark";

/** The sessionStorage key of the saved choice. */
export const THEME_KEY = "vigil-md-theme";

// eslint-disable-next-line no-restricted-globals -- the light/dark choice only
const tabStorage = (): Storage => sessionStorage;

/** The saved choice, or null when there is none (or anything else is stored under the key). */
export function readSavedTheme(): Theme | null {
  try {
    const value = tabStorage().getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null; // blocked storage
  }
}

/** Saves the choice for this tab. */
export function saveTheme(theme: Theme): void {
  try {
    tabStorage().setItem(THEME_KEY, theme);
  } catch {
    /* blocked storage: memory only */
  }
}

/** Applies the saved choice before the page is drawn (called in main.tsx), so a reload in
 * light mode on a computer set to dark does not show the dark colours first. */
export function applySavedTheme(): void {
  const saved = readSavedTheme();
  if (saved) document.documentElement.dataset.theme = saved;
}
