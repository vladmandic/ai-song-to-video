import { useComputed } from "@preact/signals";
import { useCallback, useEffect, useState } from "preact/hooks";

import { api, setApiKey } from "./api";
import { nav, openProjects, openSettings } from "./store";
import { cycleTheme, theme } from "./theme";
import { ProjectsView } from "./views/projects";
import { SeasonView } from "./views/season";
import { SettingsView } from "./views/settings";

const TOKEN_KEY = "socials_api_key";

export function App() {
  const [llmOk, setLlmOk] = useState<boolean | null>(null);
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_KEY) ?? "");
  const [editingToken, setEditingToken] = useState(false);

  const checkHealth = useCallback(() => {
    setLlmOk(null);
    api
      .health()
      .then((h) => setLlmOk(h.llm_reachable))
      .catch(() => setLlmOk(false));
  }, []);

  useEffect(() => {
    const stored = localStorage.getItem(TOKEN_KEY) ?? "";
    if (stored) setApiKey(stored);
    checkHealth();
  }, [checkHealth]);

  function saveToken(value: string) {
    setToken(value);
    if (value) localStorage.setItem(TOKEN_KEY, value);
    else localStorage.removeItem(TOKEN_KEY);
    setApiKey(value);
    setEditingToken(false);
    checkHealth();
  }

  const crumbs = useComputed(() =>
    nav.value.view === "season" && nav.value.account
      ? `${nav.value.account} / ${nav.value.season}`
      : nav.value.view === "settings"
        ? "settings"
        : ""
  );

  const llmLabel = llmOk === null ? "checking llm…" : llmOk ? "llm online" : "llm offline";

  return (
    <div class="app">
      <header class="topbar">
        <button type="button" class="brand" onClick={openProjects} title="back to projects">
          <span class="brand-mark" aria-hidden="true" />
          socials
        </button>
        {crumbs.value ? (
          <button type="button" class="crumbs" onClick={openProjects} title="back to projects">
            {crumbs.value} <span aria-hidden="true">✕</span>
          </button>
        ) : null}
        <span class="spacer" />
        {editingToken ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              saveToken(new FormData(e.currentTarget as HTMLFormElement).get("token") as string ?? "");
            }}
          >
            <input
              name="token"
              type="password"
              placeholder="api key"
              defaultValue={token}
              autoFocus
              style={{ width: "160px" }}
              aria-label="api key"
            />
          </form>
        ) : (
          <button
            type="button"
            class="iconbtn"
            onClick={() => setEditingToken(true)}
            title={token ? "api key set (click to change)" : "set API key (bearer auth)"}
            aria-label={token ? "api key set" : "set api key"}
          >
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M21 2l-2 2m-7.6 7.6a5.5 5.5 0 1 1-7.8 7.8 5.5 5.5 0 0 1 7.8-7.8zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3" />
            </svg>
          </button>
        )}
        <button
          type="button"
          class="iconbtn"
          onClick={cycleTheme}
          title={`theme: ${theme.value} (click to cycle system / light / dark)`}
          aria-label={`theme: ${theme.value}`}
        >
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />
          </svg>
        </button>
        <button type="button" class="iconbtn" onClick={openSettings} title="project settings" aria-label="settings">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="4" y1="21" x2="4" y2="14" />
            <line x1="4" y1="10" x2="4" y2="3" />
            <line x1="12" y1="21" x2="12" y2="12" />
            <line x1="12" y1="8" x2="12" y2="3" />
            <line x1="20" y1="21" x2="20" y2="16" />
            <line x1="20" y1="12" x2="20" y2="3" />
            <line x1="1" y1="14" x2="7" y2="14" />
            <line x1="9" y1="8" x2="15" y2="8" />
            <line x1="17" y1="16" x2="23" y2="16" />
          </svg>
        </button>
        <button
          type="button"
          class={`statuspill ${llmOk ? "ok" : llmOk === null ? "" : "bad"}`}
          onClick={openSettings}
          title={`${llmLabel} - open settings`}
        >
          <span class="dot" aria-hidden="true" />
          {llmLabel}
        </button>
      </header>
      {nav.value.view === "projects" ? <ProjectsView /> : null}
      {nav.value.view === "season" && nav.value.account ? (
        <SeasonView
          key={`${nav.value.account}/${nav.value.season}`}
          account={nav.value.account}
          season={nav.value.season}
        />
      ) : null}
      {nav.value.view === "settings" ? <SettingsView /> : null}
    </div>
  );
}