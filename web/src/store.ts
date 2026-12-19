import { signal } from "@preact/signals";

export type View = "projects" | "season" | "settings";

export interface NavState {
  view: View;
  account: string;
  season: string;
}

export const nav = signal<NavState>({ view: "projects", account: "", season: "" });

export function openProjects(): void {
  nav.value = { view: "projects", account: "", season: "" };
}

export function openSeason(account: string, season: string): void {
  nav.value = { view: "season", account, season };
}

export function openSettings(): void {
  nav.value = { view: "settings", account: "", season: "" };
}