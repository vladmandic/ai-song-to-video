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

  return (
    <div class="app">
      <header class="topbar">
        <h1 role="button" tabIndex={0} style={{ cursor: "pointer" }} onClick={openProjects} title="back to projects">
          socials
        </h1>
        {crumbs.value ? (
          <span class="crumbs" role="button" tabIndex={0} onClick={openProjects} title="back to projects">
            {crumbs.value} <span aria-hidden="true">✕</span>
          </span>
        ) : null}
        <span style={{ flex: 1 }} />
        <button type="button" onClick={openSettings} title="project settings">
          settings
        </button>
        <button
          type="button"
          onClick={cycleTheme}
          title="theme: cycle system / light / dark"
          style={{ padding: "8px 14px" }}
        >
          theme: {theme.value}
        </button>
        {editingToken ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              saveToken(new FormData(e.currentTarget as HTMLFormElement).get("token") as string ?? "");
            }}
          >
            <label style={{ marginRight: "4px" }}>
              api key{" "}
              <input name="token" type="password" placeholder="api key" defaultValue={token} autoFocus />
            </label>
            <button type="submit">set</button>
          </form>
        ) : (
          <button class="subtle" onClick={() => setEditingToken(true)} title="set API key (bearer auth)">
            {token ? "key set" : "no api key"}
          </button>
        )}
        <span class={`badge ${llmOk ? "ok" : llmOk === null ? "dim" : "bad"}`}>
          {llmOk === null ? "llm…" : llmOk ? "llm online" : "llm offline"}
        </span>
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