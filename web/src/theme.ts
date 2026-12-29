// Theme control (PLAN-UI phase 1): system default via prefers-color-scheme
// with a manual light/dark override persisted in localStorage. The override
// key is `socials_theme`; removing it (via the "system" cycler step) restores
// system following, including live matchMedia updates.
//
// index.html applies the same logic inline before first paint to avoid a
// flash of the wrong theme; keep the two in sync.

import { signal } from "@preact/signals";

export type ThemeChoice = "system" | "light" | "dark";

export const THEME_KEY = "socials_theme";

const media = window.matchMedia("(prefers-color-scheme: dark)");

function readStored(): ThemeChoice {
  const v = localStorage.getItem(THEME_KEY);
  return v === "light" || v === "dark" ? v : "system";
}

export const theme = signal<ThemeChoice>(readStored());

function apply(choice: ThemeChoice): void {
  const dark = choice === "dark" || (choice === "system" && media.matches);
  document.documentElement.classList.toggle("dark", dark);
}

/**Subscribe to the colour-scheme preference, preferring the modern API. */
function onSchemeChange(handler: (event: MediaQueryListEvent) => void): void {
  if (typeof media.addEventListener === "function") media.addEventListener("change", handler);
  else media.addListener(handler); // Safari < 14 ships only the legacy API
}

onSchemeChange(() => {
  if (theme.value === "system") apply("system");
});

apply(theme.value);

export function cycleTheme(): void {
  const next: ThemeChoice =
    theme.value === "system" ? "light" : theme.value === "light" ? "dark" : "system";
  theme.value = next;
  if (next === "system") localStorage.removeItem(THEME_KEY);
  else localStorage.setItem(THEME_KEY, next);
  apply(next);
}