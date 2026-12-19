import { signal } from "@preact/signals";

export type View = "projects" | "season";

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