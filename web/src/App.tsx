import type { ComponentChildren } from "preact";
import { Component } from "preact";
import { useComputed } from "@preact/signals";
import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import { api, setApiKey } from "./api";
import { Icon } from "./components";
import { RunDock, RunIndicator } from "./dock";
import { Ico } from "./icons";
import { nav, openProjects, openSettings, showAll, toggleShowAll } from "./store";
import { cycleTheme, theme } from "./theme";
import { ProjectsView } from "./views/projects";
import { SeasonView } from "./views/season";
import { SettingsView } from "./views/settings";
import { readUiWidth, setUiWidth } from "./ui-width";

const TOKEN_KEY = "socials_api_key";

/** Render-time fault containment: one throwing view (a malformed payload
 *  reaching the 4800-line season component) must not blank the whole app —
 *  the topbar stays usable and the error offers a reload. */
class ErrorBoundary extends Component<{ children?: ComponentChildren; resetKey?: string }, { error: Error | null; key?: string }> {
  componentDidCatch(error: Error) {
    this.setState({ error });
  }

  // navigating to another view must not keep showing the previous view's
  // error card: the topbar stays usable, but a stuck boundary would swallow
  // every later view too
  static getDerivedStateFromProps(props: { resetKey?: string }, state: { error: Error | null; key?: string }) {
    return props.resetKey !== state.key ? { error: null, key: props.resetKey } : null;
  }

  render(props: { children?: ComponentChildren; resetKey?: string }, state: { error: Error | null }) {
    if (!state.error) return props.children;
    return (
      <div class="card">
        <div class="card-head">
          <h3>view failed</h3>
        </div>
        <div class="error">{state.error.message}</div>
        <button type="button" class="iconbtn" onClick={() => this.setState({ error: null })}>
          retry
        </button>
      </div>
    );
  }
}

export function App() {
  const [llmOk, setLlmOk] = useState<boolean | null>(null);
  // the server's startup `--all` default for hidden projects: the filter
  // toggle's initial pressed state until the user makes an explicit choice
  const [hiddenDefault, setHiddenDefault] = useState(false);
  // request sequence guard: a focus-triggered fetch racing the 10s poll must
  // not resolve out of order (an older response overwriting a newer one)
  const healthSeqRef = useRef(0);

  const checkHealth = useCallback(() => {
    const my = ++healthSeqRef.current;
    // the null ("checking…") state only shows on the FIRST check: refreshing
    // must not blank the pill every poll tick
    api
      .health()
      .then((h) => {
        if (healthSeqRef.current === my) {
          setLlmOk(h.llm_reachable);
          setHiddenDefault(h.show_hidden === true);
        }
      })
      .catch(() => {
        if (healthSeqRef.current === my) setLlmOk(false);
      });
  }, []);

  useEffect(() => {
    const stored = localStorage.getItem(TOKEN_KEY) ?? "";
    if (stored) setApiKey(stored);
    checkHealth();
  }, [checkHealth]);

  // restore the content column width preference from settings > ui
  useEffect(() => {
    setUiWidth(readUiWidth());
  }, []);

  // keep the health pill fresh while the app is open: poll + refetch on focus
  useEffect(() => {
    const timer = setInterval(checkHealth, 10_000);
    const onFocus = () => checkHealth();
    window.addEventListener("focus", onFocus);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, [checkHealth]);

  const crumbs = useComputed(() =>
    nav.value.view === "season" && nav.value.account
      ? `${nav.value.account} / ${nav.value.season}`
      : nav.value.view === "settings"
        ? "settings"
        : ""
  );

  const llmLabel = llmOk === null ? "checking llm…" : llmOk ? "llm online" : "llm offline";
  // the filter's effective state: the user's persisted choice when made,
  // else the server's `--all` default reported by health
  const showHidden = showAll.value ?? hiddenDefault;

  return (
    <>
      <header class="topbar">
        <div class="topbar-inner">
        <button type="button" class="brand" onClick={openProjects} title="back to projects">
          {/* gradient orb logo: embedded tiny SVG so the accent colors do not
              depend on the icon font (the PUA glyph sits on top as a fallback) */}
          <svg class="brand-mark" aria-hidden="true" viewBox="0 0 20 20" width="18" height="18">
            <defs>
              <radialGradient id="brand-g" cx="32%" cy="30%" r="75%">
                <stop offset="0%" stopColor="var(--accent)" />
                <stop offset="65%" stopColor="var(--accent-strong)" />
                <stop offset="100%" stopColor="var(--accent-2)" />
              </radialGradient>
            </defs>
            <circle cx="10" cy="10" r="9" fill="url(#brand-g)" />
            <text
              class="ico"
              x="10"
              y="10"
              textAnchor="middle"
              dominantBaseline="central"
              fontSize="9"
              fill="rgba(255,255,255,0.92)"
            >
              {Ico.music}
            </text>
          </svg>
          socials
        </button>
        {crumbs.value ? (
          <button type="button" class="crumbs" onClick={openProjects} title="back to projects">
            {crumbs.value} <Icon glyph={Ico.close} />
          </button>
        ) : null}
        <span class="spacer" />
        <button
          type="button"
          class={`iconbtn${showHidden ? " active" : ""}`}
          onClick={() => toggleShowAll(showHidden)}
          title="show hidden projects"
          aria-label="show hidden projects"
          aria-pressed={showHidden}
        >
          <Icon glyph={showHidden ? Ico.eye : Ico.eyeOff} />
        </button>
        <button
          type="button"
          class="iconbtn"
          onClick={cycleTheme}
          title={`theme: ${theme.value} (click to cycle system / light / dark)`}
          aria-label={`theme: ${theme.value}`}
        >
          <Icon glyph={theme.value === "dark" ? Ico.moon : Ico.sun} />
        </button>
        <button type="button" class="iconbtn" onClick={openSettings} title="project settings" aria-label="settings">
          <Icon glyph={Ico.cog} />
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
        {/* run status: the global queue/drainer is server-wide, so its state
            sits on every route beside the LLM health pill; clicking it opens
            the run console dock */}
        <RunIndicator />
        </div>
      </header>
      <div class="app">
      <ErrorBoundary resetKey={nav.value.view === "season" ? `season/${nav.value.account}/${nav.value.season}` : nav.value.view}>
      {nav.value.view === "projects" ? <ProjectsView /> : null}
      {nav.value.view === "season" && nav.value.account ? (
        <SeasonView
          key={`${nav.value.account}/${nav.value.season}`}
          account={nav.value.account}
          season={nav.value.season}
        />
      ) : null}
      {nav.value.view === "settings" ? <SettingsView /> : null}
      </ErrorBoundary>
      </div>
      {/* the global run console: fixed at the viewport bottom, outside the
          content column so it spans the full width like the topbar */}
      <RunDock />
    </>
  );
}