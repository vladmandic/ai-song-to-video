import { useEffect, useRef, useState } from "preact/hooks";

import { api, isTerminal } from "./api";
import { Badge, ErrorText, Icon, RunLogProgress } from "./components";
import { Ico } from "./icons";
import {
  autorun,
  chainView,
  dockOpen,
  liveLog,
  liveRun,
  liveTruncated,
  progressPct,
  queueAction,
  queueBusy,
  queueError,
  queueItems,
  refreshQueue,
  runStatus,
  setAutorun,
  setDockOpen,
  stopLiveRun,
} from "./runs";

/* ---------------------------------------------------------------------------
 * The global run console.
 *
 * Two thin surfaces, one shared state (see runs.ts):
 *  - RunIndicator: the topbar pill next to the LLM status - at a glance whether
 *    the server is idle, what it is running (project included), or failed.
 *  - RunDock: a fixed bottom bar that stays visible on every route (projects,
 *    season tabs, settings) and expands into the full monitoring panel:
 *    progress bars, clear/run/stop, the global queue table and the live log.
 *
 * The dock owns the ONLY queue poller in the app: it is mounted once at app
 * level, the queue is global, and every surface reads the same signals.
 * ------------------------------------------------------------------------ */

const POLL_MS = 2500;

/** Topbar run status pill: dot + one-line status; clicking toggles the dock,
 *  so the pill is the dock's switch from anywhere in the app. Reads the run
 *  signals during render, so Preact re-renders it on every tick. */
export function RunIndicator() {
  const status = runStatus();
  const open = dockOpen.value;
  return (
    <button
      type="button"
      class={`statuspill ${status.cls}`}
      aria-expanded={open}
      onClick={() => setDockOpen(!open)}
      title={`${status.label} - ${open ? "collapse" : "open"} the run console`}
    >
      <span class="dot" aria-hidden="true" />
      {status.label}
    </button>
  );
}

export function RunDock() {
  const open = dockOpen.value;
  const items = queueItems.value;
  const error = queueError.value;
  const busy = queueBusy.value;
  const run = liveRun.value;
  const logText = liveLog.value;
  const truncated = liveTruncated.value;
  const status = runStatus();
  // the tracked chain drives the overall bar; a lone adopted run (started in
  // another tab, no chain) mirrors its own progress instead
  const chain = chainView();
  const tasks = chain.tasks.length ? chain.tasks : run ? [run.workflow] : [];
  const completed = chain.tasks.length ? chain.completed : 0;
  const anyPending = items.some((i) => i.status === "pending");
  const anyRunning = items.some((i) => i.status === "running");
  const liveRunBusy = Boolean(run && !isTerminal(run));
  const logRef = useRef<HTMLDivElement>(null);
  // follow-to-tail: on by default, released when the user scrolls up (e.g. to
  // read an error) and restored when they scroll back down
  const [stickToTail, setStickToTail] = useState(true);
  // the log is opt-in: the queue table + progress bars are the default view,
  // checking "log" reveals the raw run stream
  const [showLog, setShowLog] = useState(false);

  // the single queue poller: keep the console (and the topbar pill) in sync
  // with the server's queue, and adopt whatever it reports as running
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        await refreshQueue();
        if (alive) queueError.value = "";
      } catch (err) {
        if (alive) queueError.value = (err as Error).message;
      }
    };
    void tick();
    const id = window.setInterval(() => void tick(), POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  // an open panel overlays the page bottom: tell the stylesheet so it reserves
  // room and the last card is never hidden behind the console
  useEffect(() => {
    document.body.dataset.dock = open ? "open" : "closed";
  }, [open]);

  useEffect(() => {
    if (stickToTail) logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [logText, stickToTail]);

  function onLogScroll() {
    const el = logRef.current;
    if (!el) return;
    setStickToTail(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
  }

  return (
    <div class={`dock${open ? " open" : ""}`}>
      {/* always-visible status bar: the collapsed half of the console */}
      <div class="dock-bar">
        <span class={`dock-led ${status.cls}`} aria-hidden="true" />
        <span class="dock-status">{status.label}</span>
        {liveRunBusy && run ? (
          <span class="dock-mini">
            <span
              class="dock-mini-track"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={progressPct(run)}
              aria-label={`${run.workflow} progress`}
            >
              <span class="dock-mini-fill" style={{ width: `${progressPct(run)}%` }} />
            </span>
            <span class="dock-mini-pct">{progressPct(run)}%</span>
          </span>
        ) : null}
        <span class="spacer" />
        {/* one stop control at a time: this is the COLLAPSED bar's escape
            hatch - the open panel's clear/run/stop row owns it otherwise */}
        {liveRunBusy && !open ? (
          <button
            class="stop ico-btn"
            type="button"
            title="Stop the active run at its next checkpoint; the queue stops there too"
            onClick={() => void stopLiveRun()}
          >
            <Icon glyph={Ico.stop} />
            stop
          </button>
        ) : null}
        <button
          class="ico-btn dock-toggle"
          type="button"
          aria-expanded={open}
          title={open ? "Collapse the run console" : "Open the run console"}
          onClick={() => setDockOpen(!open)}
        >
          <Icon glyph={open ? Ico.chevronDown : Ico.chevronUp} />
        </button>
      </div>
      {open ? (
        <div class="dock-panel">
          <div class="run-log-head">
            <span class="muted">
              {liveRunBusy && run ? (
                <>
                  current job: <b>{run.workflow}</b> · run {run.id} — <Badge state={run.status} />
                </>
              ) : (
                "server idle"
              )}
              {truncated ? " (showing the server-side tail)" : ""}
            </span>
            <span class="run-log-toggles">
              <label class="run-log-stick">
                <input
                  type="checkbox"
                  checked={stickToTail}
                  onChange={(e) => setStickToTail((e.target as HTMLInputElement).checked)}
                />
                follow
              </label>
              <label class="run-log-stick">
                <input
                  type="checkbox"
                  checked={showLog}
                  onChange={(e) => setShowLog((e.target as HTMLInputElement).checked)}
                />
                log
              </label>
              <label
                class="run-log-stick"
                title="when on, staged work starts as soon as it is queued; when off, it waits for the run click"
              >
                <input
                  type="checkbox"
                  checked={autorun.value}
                  onChange={(e) => setAutorun((e.target as HTMLInputElement).checked)}
                />
                autorun
              </label>
            </span>
          </div>
          {tasks.length || run ? (
            <RunLogProgress tasks={tasks} completed={completed} run={run} busy={anyRunning || liveRunBusy} />
          ) : null}
          <ErrorText error={error || chain.failure} />
          <div class="row">
            <button
              class="warn big ico-btn"
              type="button"
              disabled={busy || items.length === 0}
              title="Clear the queue (an in-flight run finishes)"
              onClick={() => void queueAction(() => api.queueClear())}
            >
              <Icon glyph={Ico.trash} />
              clear
            </button>
            <button
              class="accent big ico-btn"
              type="button"
              disabled={busy || !anyPending || anyRunning}
              title="Execute every pending queue item, one at a time, in queue order (resumes the queue after a failure)"
              onClick={() => void queueAction(() => api.queueRun())}
            >
              <Icon glyph={Ico.play} />
              run
            </button>
            <button
              class="stop big ico-btn"
              type="button"
              disabled={!run || isTerminal(run)}
              title="Stop the active run at its next checkpoint; the queue stops there too"
              onClick={() => void stopLiveRun()}
            >
              <Icon glyph={Ico.stop} />
              stop
            </button>
          </div>
          <div class="queue-block">
            <h5>queue</h5>
            {items.length === 0 ? (
              <p class="muted">queue empty</p>
            ) : (
              <table class="video-table">
                <thead>
                  <tr>
                    <th>project</th>
                    <th>workflow</th>
                    <th>status</th>
                    <th>note</th>
                    <th>actions</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((i) => (
                    <tr key={i.id}>
                      <td>
                        {i.account} / {i.season}
                      </td>
                      <td>{i.workflow}</td>
                      <td title={i.error || undefined}>
                        <Badge state={i.status} />
                      </td>
                      <td class="muted" title={i.note || undefined}>
                        {i.note || ""}
                      </td>
                      <td class="row-actions">
                        {i.status === "pending" ? (
                          <>
                            <button
                              class="ico-btn small"
                              type="button"
                              disabled={busy || anyRunning}
                              title="run this item now"
                              onClick={() => void queueAction(() => api.queueRunItem(i.id))}
                            >
                              <Icon glyph={Ico.play} />
                            </button>
                            <button
                              class="ico-btn small"
                              type="button"
                              disabled={busy}
                              title="remove from the queue"
                              onClick={() => void queueAction(() => api.queueRemove(i.id))}
                            >
                              <Icon glyph={Ico.trash} />
                            </button>
                          </>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
          {showLog ? (
            <div ref={logRef} class="textpanel runlog" onScroll={onLogScroll} tabIndex={0}>
              <pre>{logText || (anyRunning ? "waiting for the first lines…" : "(no log captured)")}</pre>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}