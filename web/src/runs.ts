import { signal } from "@preact/signals";

import { api, isTerminal, type QueueItem, type RunRequest, type RunStatus, type Workflow } from "./api";

/* ---------------------------------------------------------------------------
 * Global run state. The server drains ONE serial queue for every project, and
 * `run <id>` / `run <id>/log` / `/queue` are all addressed by id, so nothing
 * here is season-scoped: the run console (dock) and the topbar indicator read
 * these signals wherever they are mounted, and the workspace only stages work.
 *
 * Module scope (not a component) on purpose:
 *  - a run outlives tab switches, route changes and page reloads,
 *  - react-hooks' immutability rule rejects signal writes from event handlers,
 *    but not writes performed in module-level functions (the setters below),
 *  - signals created at module level are not hook return values, so any
 *    component may write them through those setters.
 * ------------------------------------------------------------------------ */

/** The run the console currently follows (any project). */
export const liveRun = signal<RunStatus | null>(null);
export const liveLog = signal("");
export const liveTruncated = signal(false);
export const liveRunId = signal("");
/** Guards log responses: only the newest fetch for the tracked run may win. */
export const logFetchSeq = { value: 0 };

/** The chain the user staged from the workspace: which project started it and
 *  which workflows / queue items belong to it. A chain outlives the tab, so it
 *  is remembered here instead of in component state. */
export const chainOwner = signal("");
export const chainSteps = signal<string[]>([]);
export const chainIds = signal<string[]>([]);

/** The global queue, as the server reports it (in-memory, lost on restart). */
export const queueItems = signal<QueueItem[]>([]);
export const queueError = signal("");
/** True while a queue mutation (drain / clear / row action) is in flight: both
 *  the dock buttons and the workspace gate on it. */
export const queueBusy = signal(false);

const DOCK_KEY = "socials.dock.open";

function readDockOpen(): boolean {
  try {
    return localStorage.getItem(DOCK_KEY) === "1";
  } catch {
    return false;
  }
}

/** The dock's collapsed/expanded state: sticky across reloads, so a user who
 *  watches the log keeps that layout. Collapsed by default - the topbar
 *  indicator plus the dock's own bar carry the status either way. */
export const dockOpen = signal(readDockOpen());

export function setDockOpen(open: boolean) {
  dockOpen.value = open;
  try {
    localStorage.setItem(DOCK_KEY, open ? "1" : "0");
  } catch {
    // private-mode / quota: the state simply does not survive a reload
  }
}

const AUTORUN_KEY = "socials.autorun";

/** Queued items execute immediately once staged (the dock drains the queue
 *  right after staging); unchecked, staged work waits for the explicit run
 *  click. Sticky across reloads; on by default (the pre-existing behavior). */
export const autorun = signal(
  (() => {
    try {
      return localStorage.getItem(AUTORUN_KEY) !== "0";
    } catch {
      return true;
    }
  })(),
);

export function setAutorun(on: boolean) {
  autorun.value = on;
  try {
    localStorage.setItem(AUTORUN_KEY, on ? "1" : "0");
  } catch {
    // private-mode / quota: the preference simply does not survive a reload
  }
}

export function setChainState(patch: { owner?: string; steps?: string[]; ids?: string[] }) {
  if (patch.owner !== undefined) chainOwner.value = patch.owner;
  if (patch.steps !== undefined) chainSteps.value = patch.steps;
  if (patch.ids !== undefined) chainIds.value = patch.ids;
}

/** Forget the tracked run (season switch, or an explicit detach). */
export function resetLive() {
  liveRun.value = null;
  liveRunId.value = "";
  liveLog.value = "";
  liveTruncated.value = false;
  logFetchSeq.value += 1; // supersede any in-flight log fetch
}

function track(run: RunStatus) {
  if (liveRunId.value !== run.id) {
    logFetchSeq.value += 1;
    liveRunId.value = run.id;
    liveLog.value = "";
    liveTruncated.value = false;
  }
  liveRun.value = run;
  const my = logFetchSeq.value;
  api
    .runLog(run.id)
    .then((log) => {
      if (logFetchSeq.value !== my || liveRunId.value !== run.id) return;
      liveLog.value = log.text;
      liveTruncated.value = log.truncated;
    })
    .catch(() => {
      // no log captured (yet): a later poll retries
    });
}

/** Attach a run to the console (a run the user just started, or one adopted
 *  from the queue / another browser). Fetches its log right away: a fast run
 *  (a fully reused workflow) can already be terminal by the time the queue
 *  poll sees it, and the season heartbeat only adopts NON-terminal runs. */
export function attachRun(run: RunStatus | null) {
  if (!run) {
    resetLive();
    return;
  }
  track(run);
}

/** Adopt an in-flight run out of a season's run list: ours, or one started
 *  from another tab/browser. Once the followed run ends its outcome stays on
 *  screen instead of being dropped. */
export function adoptFromSeasonRuns(runs: RunStatus[]) {
  const inFlight = runs.find((r) => r.status === "queued" || r.status === "running");
  const trackedId = liveRunId.value;
  const mine = trackedId ? runs.find((r) => r.id === trackedId) : undefined;
  // the run the user attached wins over any other in-flight run: otherwise the
  // next tick displaces it with the queue's run and the console's stop button
  // cancels the wrong one while the chain keeps submitting
  const mineActive = mine && (mine.status === "queued" || mine.status === "running");
  let next: RunStatus | null = null;
  if (mine && mineActive) {
    next = mine;
  } else if (inFlight) {
    next = inFlight;
  } else if (mine && (!liveRun.value || mine.finished_at !== liveRun.value.finished_at)) {
    next = mine; // the followed run just finished: keep its outcome
  }
  if (!next) return; // nothing to track: the console stays as-is
  track(next);
}

/** What the run console shows about the tracked chain: task plan, how many
 *  tasks finished, and the failed task's message (empty when healthy). */
export function chainView() {
  const items = queueItems.value;
  const tracked = chainIds.value.length ? items.filter((i) => chainIds.value.includes(i.id)) : [];
  const failed = tracked.find((i) => i.status === "failed");
  return {
    tasks: chainSteps.value.length ? chainSteps.value : [],
    completed: tracked.filter((i) => i.status === "succeeded").length,
    failure: failed ? `${failed.workflow}: ${failed.error || failed.status}` : "",
  };
}

/** True while the queue itself has pending or running work (any project). */
export function queueActive() {
  return queueItems.value.some((i) => i.status === "pending" || i.status === "running");
}

/** True while the tracked run has not reached a terminal state. */
export function liveActive() {
  const run = liveRun.value;
  return Boolean(run && !isTerminal(run));
}

/** Refetch the global queue and adopt whatever it says is running: a running
 *  item's run takes the console immediately (its progress/log/stop attach at
 *  once instead of waiting for the season heartbeat), and when nothing is
 *  running the tracked chain's newest finished run is adopted too - a fast item
 *  can complete between polls, and then its log would otherwise never arrive.
 *  Returns the fresh list so callers can render from it. */
export async function refreshQueue(): Promise<QueueItem[]> {
  const next = await api.queue();
  queueItems.value = next;
  const running = next.find((i) => i.status === "running" && i.run_id);
  if (!running) {
    // nothing running: a fast item can complete between polls (a fully reused
    // workflow finishes in under a second), so adopt the tracked chain's newest
    // finished run too - otherwise its log never reaches the console
    if (chainIds.value.length) {
      const done = next.filter((i) => i.run_id && chainIds.value.includes(i.id));
      const newest = done[done.length - 1];
      if (newest && newest.run_id && newest.run_id !== liveRunId.value) {
        try {
          attachRun(await api.run(newest.run_id));
        } catch {
          // retry on the next tick
        }
      }
    }
    return next;
  }
  if (running.run_id !== liveRun.value?.id) {
    try {
      attachRun(await api.run(running.run_id));
    } catch {
      // the run may have ended already: the next tick retries
    }
  }
  return next;
}

/** Run one queue mutation (drain / clear / per-row run|remove) and refetch.
 *  Shared by every surface that can touch the queue. */
export async function queueAction(fn: () => Promise<unknown>) {
  queueBusy.value = true;
  try {
    await fn();
    queueItems.value = await refreshQueue();
    queueError.value = "";
  } catch (err) {
    queueError.value = (err as Error).message;
  } finally {
    queueBusy.value = false;
  }
}

/** Stage one season's selected workflows into the queue (pipeline order, one
 *  add per workflow, current options) and remember them as the tracked chain so
 *  the console can report overall progress and the failure. Enqueueing happens
 *  HERE, at module level: the react-hooks immutability rule rejects signal
 *  writes from component event handlers. Throws on the first failed add so the
 *  caller can surface it. */
export async function stageWork(input: {
  account: string;
  season: string;
  steps: Workflow[];
  /** shared by every staged workflow; `workflow` is filled per add */
  options: Omit<RunRequest, "workflow">;
}): Promise<void> {
  queueBusy.value = true;
  queueError.value = "";
  try {
    const before = new Set(queueItems.value.map((i) => i.id));
    const added: string[] = [];
    for (const workflow of input.steps) {
      const list = await api.queueAdd({
        account: input.account,
        season: input.season,
        options: { ...input.options, workflow },
      });
      added.push(...list.filter((i) => !before.has(i.id)).map((i) => i.id));
    }
    setChainState({ owner: `${input.account}/${input.season}`, steps: input.steps, ids: added });
    queueItems.value = await refreshQueue();
    if (autorun.value) await autoDrain();
  } finally {
    queueBusy.value = false;
  }
}

/** Start the queue drain right after an autorun staging. Draining and adding
 *  race on the server's busy flag, so a 409 gets one retry - by then the
 *  in-flight drain has picked the new items up (or finished, and this call
 *  starts the queue for real). A second 409 means something else owns the
 *  queue; surface it instead of swallowing it. */
async function autoDrain(): Promise<void> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      await queueAction(() => api.queueRun());
      return;
    } catch (err) {
      const msg = (err as Error).message;
      const conflict = msg.includes("409") || msg.toLowerCase().includes("already") || msg.toLowerCase().includes("nothing pending");
      if (!conflict || attempt >= 1) {
        queueError.value = msg;
        return;
      }
      await refreshQueue();
    }
  }
}

/** Ask the server to abort the tracked run; the poll picks up the terminal
 *  status on its own tick. */
export async function stopLiveRun() {
  const run = liveRun.value;
  if (!run) return;
  try {
    attachRun(await api.cancelRun(run.id));
  } catch {
    // the run may have finished already: the next tick resolves the state
  }
}

/** One-line status for the topbar indicator and the dock's collapsed bar. */
export function runStatus(): { cls: "ok" | "bad" | "warn" | ""; label: string } {
  const items = queueItems.value;
  const running = items.find((i) => i.status === "running");
  const pending = items.filter((i) => i.status === "pending").length;
  const run = liveRun.value;
  if (running) {
    const tail = run && !isTerminal(run) && run.progress ? ` · ${progressPct(run)}%` : "";
    return { cls: "warn", label: `${running.workflow} · ${running.account} / ${running.season}${tail}` };
  }
  if (run && !isTerminal(run)) {
    return { cls: "warn", label: `${run.workflow} · ${run.account} / ${run.season}` };
  }
  if (pending) return { cls: "warn", label: `${pending} queued` };
  const failed: { workflow: string; account: string; season: string } | undefined =
    items.find((i) => i.status === "failed") ??
    (run && isTerminal(run) && run.status === "failed" ? run : undefined);
  if (failed) {
    return { cls: "bad", label: `${failed.workflow} failed · ${failed.account} / ${failed.season}` };
  }
  return { cls: "", label: "idle" };
}

/** Overall fraction of the tracked run, for the compact indicators. */
export function progressPct(run: RunStatus): number {
  const prog = run.progress;
  if (!prog || prog.total <= 0) return isTerminal(run) && run.status === "succeeded" ? 100 : 0;
  return Math.min(100, Math.round(((prog.done + (prog.detail ?? 0)) / prog.total) * 100));
}