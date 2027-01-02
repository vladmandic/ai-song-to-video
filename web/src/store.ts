import { signal } from "@preact/signals";

export type View = "projects" | "season" | "settings";
/** Season workspace segment tabs; ids match the tab bar in SeasonView. */
export type SeasonTab =
  | "workspace"
  | "init"
  | "audio"
  | "asr"
  | "image"
  | "guides"
  | "prompts"
  | "videos"
  | "dlss"
  | "watermark"
  | "runs"
  | "artifacts";

export interface NavState {
  view: View;
  account: string;
  season: string;
  tab: SeasonTab;
}

export const SEASON_TABS: readonly SeasonTab[] = [
  "workspace",
  "init",
  "audio",
  "asr",
  "image",
  "guides",
  "prompts",
  "videos",
  "dlss",
  "watermark",
  "runs",
  "artifacts",
];

const DEFAULT_NAV: NavState = { view: "projects", account: "", season: "", tab: "workspace" };

/** Parse a hash fragment (location.hash) into navigation state.
 *  Hash routing keeps deep links / refresh / back-forward working while the
 *  server serves web/dist as plain static files (no SPA fallback needed). */
export function parseHash(hash: string): NavState {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (parts[0] === "settings") return { ...DEFAULT_NAV, view: "settings" };
  if (parts.length >= 2 && parts[0] && parts[1]) {
    const tab = SEASON_TABS.includes(parts[2] as SeasonTab) ? (parts[2] as SeasonTab) : "workspace";
    return { view: "season", account: parts[0], season: parts[1], tab };
  }
  return { ...DEFAULT_NAV };
}

/** Serialize navigation state into a hash fragment. */
export function navHash(s: NavState): string {
  if (s.view === "settings") return "#/settings";
  if (s.view === "season" && s.account && s.season)
    return `#/${encodeURIComponent(s.account)}/${encodeURIComponent(s.season)}/${s.tab}`;
  return "#/";
}

/** Restore nav from the URL on load; a refresh re-opens the same view/tab.
 *  A hash that parses to a DIFFERENT canonical state (unknown tab segment,
 *  junk paths) is rewritten via replaceState so the address bar and the
 *  nav signal never silently disagree. */
const initial = typeof location !== "undefined" ? parseHash(location.hash) : null;

export const nav = signal<NavState>(initial ?? { ...DEFAULT_NAV });

if (initial !== null && navHash(initial) !== location.hash) {
  history.replaceState(null, "", navHash(initial));
}

/** Update the URL hash (pushState keeps tab-by-tab back/forward history);
 *  identical hashes are no-ops (openProjects on the projects home is a
 *  no-op URL-wise). */
function writeHash(next: NavState): void {
  const hash = navHash(next);
  if (location.hash !== hash) history.pushState(null, "", hash);
}

export function openProjects(): void {
  const next: NavState = { ...DEFAULT_NAV };
  nav.value = next;
  writeHash(next);
}

export function openSeason(account: string, season: string, tab: SeasonTab = "workspace"): void {
  const next: NavState = { view: "season", account, season, tab };
  nav.value = next;
  writeHash(next);
}

/** Change only the active season segment; keeps account/season, updates the tab. */
export function openSeasonTab(tab: SeasonTab): void {
  const next: NavState = { ...nav.value, tab };
  nav.value = next;
  writeHash(next);
}

export function openSettings(): void {
  const next: NavState = { ...DEFAULT_NAV, view: "settings" };
  nav.value = next;
  writeHash(next);
}

// back / forward buttons: re-parse the hash into the nav signal
window.addEventListener("popstate", () => {
  nav.value = parseHash(location.hash);
});

const SHOW_ALL_KEY = "socials_show_all";

/** Hidden-project filter (the server's `--all`): null = follow the server's
 * startup default (health reports it), true/false = an explicit user choice
 * persisted across reloads. The topbar filter button toggles it; the project
 * listing and the character picker pass it to the API. */
function readShowAll(): boolean | null {
  const stored = typeof localStorage !== "undefined" ? localStorage.getItem(SHOW_ALL_KEY) : null;
  return stored === null ? null : stored === "1";
}

export const showAll = signal<boolean | null>(readShowAll());

/** Flip the filter relative to the CURRENT effective state (the server
 * default while no explicit choice exists) and persist the choice. */
export function toggleShowAll(effective: boolean): void {
  const next = !effective;
  showAll.value = next;
  if (typeof localStorage !== "undefined") localStorage.setItem(SHOW_ALL_KEY, next ? "1" : "0");
}