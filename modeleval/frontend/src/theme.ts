// Theme preference: persisted in localStorage, default "system" (no explicit
// choice — the CSS `@media (prefers-color-scheme: dark)` block in
// styles/tokens.css governs). Explicit "light"/"dark" writes
// `<html data-theme="…">`, which tokens.css's `[data-theme]` overrides win
// against the media query. NFR-1: no network, no external state — just
// localStorage + a DOM attribute.
import { useCallback, useEffect, useState } from "react";

export type ThemePreference = "system" | "light" | "dark";

const STORAGE_KEY = "kmeval-theme";

function isThemePreference(v: string | null): v is "light" | "dark" {
  return v === "light" || v === "dark";
}

/** Reads the stored preference; "system" if unset or storage is unavailable. */
export function getStoredTheme(): ThemePreference {
  try {
    const v = window.localStorage.getItem(STORAGE_KEY);
    return isThemePreference(v) ? v : "system";
  } catch {
    // Storage can throw (private browsing, disabled cookies) — degrade to system.
    return "system";
  }
}

/** Persists the preference; "system" clears the stored override. */
export function storeTheme(pref: ThemePreference): void {
  try {
    if (pref === "system") window.localStorage.removeItem(STORAGE_KEY);
    else window.localStorage.setItem(STORAGE_KEY, pref);
  } catch {
    // Non-fatal: the in-memory/DOM state still applies for this session.
  }
}

/** Writes (or clears) `data-theme` on the root element for tokens.css to read. */
export function applyTheme(pref: ThemePreference): void {
  const root = document.documentElement;
  if (pref === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", pref);
}

/**
 * React hook: current theme preference + a setter that persists and applies
 * it. Applies the stored preference on mount (covers direct navigation to
 * any route, not just ones that render the toggle).
 */
export function useThemePreference(): [ThemePreference, (pref: ThemePreference) => void] {
  const [pref, setPrefState] = useState<ThemePreference>(() => getStoredTheme());

  useEffect(() => {
    applyTheme(pref);
    // Only on mount do we need to sync from storage; pref itself already
    // reflects the latest call to setPref below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const setPref = useCallback((next: ThemePreference) => {
    setPrefState(next);
    storeTheme(next);
    applyTheme(next);
  }, []);

  return [pref, setPref];
}
