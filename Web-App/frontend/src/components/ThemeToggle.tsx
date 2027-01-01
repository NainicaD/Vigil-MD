import { useEffect, useState, useSyncExternalStore } from "react";
import { readSavedTheme, saveTheme, type Theme } from "../lib/themeStore";
import { Icon } from "./icons";

const DARK_QUERY = "(prefers-color-scheme: dark)";

function subscribe(onChange: () => void): () => void {
  if (typeof window.matchMedia !== "function") return () => undefined;
  const media = window.matchMedia(DARK_QUERY);
  media.addEventListener("change", onChange);
  return () => media.removeEventListener("change", onChange);
}

function systemTheme(): Theme {
  return typeof window.matchMedia === "function" && window.matchMedia(DARK_QUERY).matches ? "dark" : "light";
}

/**
 * Light or dark. The page starts with the computer's own setting; this button overrides it
 * and is remembered for this tab (lib/themeStore.ts): a reload keeps it, a new tab starts again
 * from the computer's setting.
 */
export function ThemeToggle() {
  const system = useSyncExternalStore(subscribe, systemTheme, () => "light" as Theme);
  const [chosen, setChosen] = useState<Theme | null>(readSavedTheme);
  const theme = chosen ?? system;
  const next: Theme = theme === "dark" ? "light" : "dark";

  // The colours live in CSS (styles.css); this only tells it which set to use.
  useEffect(() => {
    const root = document.documentElement;
    if (chosen) root.dataset.theme = chosen;
    else delete root.dataset.theme;
    return () => {
      delete root.dataset.theme;
    };
  }, [chosen]);

  const choose = () => {
    setChosen(next);
    saveTheme(next);
  };

  const label = next === "dark" ? "Switch to dark mode" : "Switch to light mode";
  return (
    <button type="button" className="icon-btn theme-toggle" onClick={choose} title={label}>
      <Icon name={next === "dark" ? "moon" : "sun"} />
      <span className="visually-hidden">{label}</span>
    </button>
  );
}
