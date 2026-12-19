import { useComputed } from "@preact/signals";
import { useEffect, useState } from "preact/hooks";

import { api } from "./api";
import { nav, openProjects } from "./store";
import { ProjectsView } from "./views/projects";
import { SeasonView } from "./views/season";

export function App() {
  const [llmOk, setLlmOk] = useState<boolean | null>(null);

  useEffect(() => {
    api
      .health()
      .then((h) => setLlmOk(h.llm_reachable))
      .catch(() => setLlmOk(false));
  }, []);

  const crumbs = useComputed(() =>
    nav.value.view === "season" && nav.value.account
      ? `${nav.value.account} / ${nav.value.season}`
      : ""
  );

  return (
    <div class="app">
      <header class="topbar">
        <h1 style={{ cursor: "pointer" }} onClick={openProjects} title="back to projects">
          socials
        </h1>
        {crumbs.value ? (
          <span class="crumbs" onClick={openProjects}>
            {crumbs.value} ✕
          </span>
        ) : null}
        <span style={{ flex: 1 }} />
        <span class={`badge ${llmOk ? "ok" : llmOk === null ? "dim" : "bad"}`}>
          {llmOk === null ? "llm…" : llmOk ? "llm online" : "llm offline"}
        </span>
      </header>
      {nav.value.view === "projects" ? <ProjectsView /> : null}
      {nav.value.view === "season" && nav.value.account ? (
        <SeasonView account={nav.value.account} season={nav.value.season} />
      ) : null}
    </div>
  );
}