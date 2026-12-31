import type { ComponentChildren, CSSProperties } from "preact";
import { signal, useSignal } from "@preact/signals";
import { defaultStyles, JsonView } from "react-json-view-lite";
import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import {
  api,
  isTerminal,
  activeRunOf,
  pollRun,
  pollSeasonStatus,
  type ArtifactFile,
  type RunProgress,
  type RunStatus,
  type QueueItem,
  type SeasonConfig,
  type SeasonStatus,
  type Settings,
  type SongInfo,
  type VideoInfo,
  type Workflow,
} from "../api";
import {
  Badge,
  Card,
  CheckField,
  ErrorText,
  Icon,
  RangeField,
  SelectField,
  TextArea,
  TextField,
  TypedConfirm,
  aspectLabel,
  splitLoraSpec,
  useTelaCatalog,
} from "../components";
import { Ico, type IcoGlyph } from "../icons";
import { nav, openProjects, openSeasonTab, type SeasonTab as Tab } from "../store";

export type SeasonViewProps = { account: string; season: string };

// live-run pane state lives at module scope (not inside SeasonView) so the
// progress bar and log survive tab switches AND the react-hooks rules accept
// writes from SeasonView's callbacks: signals created outside a component
// are not hook return values, so capturing them is unrestricted. App keys
// SeasonView by account/season and every action is season-scoped, so the
// module state never leaks across accounts; switching seasons simply resets
// it via the setter below.
const liveRun = signal<RunStatus | null>(null);
const liveLog = signal("");
const liveTruncated = signal(false);
const liveRunId = signal("");
const logFetchSeq = { value: 0 };
// Multi-step run-chain state lives at module scope: the chain closure keeps
// running while the user switches tabs (which unmounts WorkspaceTab), so
// per-mount useState would hide its busy/current/failed state after a
// remount. chainOwner ties the state to the season it started for, so it
// never bleeds into a different season's workspace.
const chainOwner = signal("");
const chainBusy = signal(false);
const chainCurrent = signal<Workflow | "">("");
const chainFailed = signal("");
// the chain's task plan + completed count: drives the run-log card's overall
// progress bar (all selected workflows combined). A lone adopted run has no
// chain and mirrors its own progress onto both bars instead.
const chainSteps = signal<string[]>([]);
const chainDone = signal(0);

/** Chain writes go through this module-scope helper: the react-hooks
 *  immutability rule rejects direct signal writes from the run-chain
 *  event handler, but not writes performed here at module level. */
function setChainState(patch: {
  owner?: string;
  busy?: boolean;
  current?: Workflow | "";
  failed?: string;
  steps?: string[];
  completed?: number;
}) {
  if (patch.owner !== undefined) chainOwner.value = patch.owner;
  if (patch.busy !== undefined) chainBusy.value = patch.busy;
  if (patch.current !== undefined) chainCurrent.value = patch.current;
  if (patch.failed !== undefined) chainFailed.value = patch.failed;
  if (patch.steps !== undefined) chainSteps.value = patch.steps;
  if (patch.completed !== undefined) chainDone.value = patch.completed;
}

export function SeasonView(props: SeasonViewProps) {
  // the active tab lives in the URL (via the nav store): refresh (F5), deep
  // links and back/forward all reopen the same segment tab
  const urlTab: Tab = nav.value.tab;
  // useSignal (not signal()): memoized per component instance, so the
  // callback deps below stay stable and writes trigger subscribed re-renders
  const status = useSignal<SeasonStatus | null>(null);
  const statusError = useSignal("");
  const seqRef = useRef(0);

  // live run state lives at module scope (see the top-of-file comment):
  // the progress bar + log pane survive tab switches and the callbacks
  // above write it freely

  /** Follow *fresh* season status into the live run pane: adopt an in-flight
   *  run (ours, or one started from another tab/browser); once the followed
   *  run ends, keep showing its outcome instead of dropping it. */
  const setLiveState = useCallback(
    (fresh: SeasonStatus) => {
      const inFlight = fresh.runs.find((r) => activeRunOf([r]));
      const trackedId = liveRunId.value;
      const mine = trackedId ? fresh.runs.find((r) => r.id === trackedId) : undefined;
      let next: RunStatus | null = null;
      // the run the user attached (workspace chain, videos tab, dlss tab) wins
      // over any other in-flight run: otherwise the next tick displaces it with
      // the queue's run and the pane's stop button cancels the wrong one while
      // the chain keeps submitting
      const mineActive = mine && activeRunOf([mine]);
      if (mine && mineActive) {
        next = mine;
      } else if (inFlight) {
        next = inFlight;
      } else if (mine && (!liveRun.value || mine.finished_at !== liveRun.value.finished_at)) {
        next = mine; // the followed run just finished: keep its outcome
      }
      if (!next) return; // nothing to track: the current pane stays as-is
      if (liveRunId.value !== next.id) {
        logFetchSeq.value += 1; // supersede any in-flight log fetch
        liveRunId.value = next.id;
        liveLog.value = "";
        liveTruncated.value = false;
      }
      liveRun.value = next;
      const my = logFetchSeq.value;
      api
        .runLog(next.id)
        .then((log) => {
          if (logFetchSeq.value !== my || liveRunId.value !== next?.id) return;
          liveLog.value = log.text;
          liveTruncated.value = log.truncated;
        })
        .catch(() => {
          // no log captured (yet)
        });
    },
    []
  );

  /** Attach a freshly started run to the live pane (used by the run loop in
   *  the workspace tab; the live poller below tails it to a terminal state). */
  const setLiveRun = useCallback(
    (run: RunStatus | null) => {
      if (!run) {
        liveRunId.value = "";
        logFetchSeq.value += 1;
        liveRun.value = null;
        return;
      }
      if (liveRunId.value !== run.id) {
        logFetchSeq.value += 1;
        liveRunId.value = run.id;
        liveLog.value = "";
        liveTruncated.value = false;
      }
      liveRun.value = run;
    },
    []
  );

  const reload = useCallback(() => {
    const my = ++seqRef.current; // drops late responses when switching accounts
    api
      .seasonStatus(props.account, props.season)
      .then((s) => {
        if (seqRef.current !== my) return;
        status.value = s;
        statusError.value = "";
        // a fresh server read: adopt any in-flight run (covers remounts and
        // runs started from another tab)
        setLiveState(s);
      })
      .catch((err: Error) => {
        if (seqRef.current !== my) return;
        statusError.value = err.message;
      });
  }, [props.account, props.season, status, statusError, setLiveState]);

  // App keys this view by account/season, so switching always remounts with
  // fresh signals; but the live pane signals live at module scope and would
  // otherwise leak the PREVIOUS season's finished-run pane into a season with
  // no runs (setLiveState never clears, it only adopts). Reset on mount;
  // the reload below re-adopts any run actually in flight here.
  useEffect(() => {
    liveRun.value = null;
    liveRunId.value = "";
    liveLog.value = "";
    liveTruncated.value = false;
    logFetchSeq.value += 1; // supersede any in-flight log fetch
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // while a run is in flight the season status (progress bar, finished
  // videos) keeps refreshing; after it ends the pane stays for its log.
  // The request ref is consumed by the apply effect above on each tick.
  useEffect(() => {
    const run = liveRun.value;
    if (!run) return;
    const stop = pollSeasonStatus(
      props.account,
      props.season,
      (fresh) => {
        status.value = fresh;
        setLiveState(fresh);
      },
      (fresh) => {
        const tracked = fresh.runs.find((r) => r.id === liveRunId.value);
        return Boolean(tracked) && !isTerminal(tracked as RunStatus);
      },
      2000
    );
    return stop;
    // the effect lifetime is pinned to liveRunId: reading .value in the dep
    // array subscribes this component (module-scope signals), so switching
    // the tracked run restarts the poller. The rule below assumes React and
    // cannot see that, hence the disable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [liveRunId.value, props.account, props.season, status, setLiveState, reload]);

  // slow heartbeat: the fast poller above is pinned to the tracked run and
  // stops once it goes terminal, so a run started from another tab/browser
  // would never be adopted into this pane. Adopt in-flight runs from here.
  useEffect(() => {
    const id = window.setInterval(() => {
      const tracked = liveRun.value;
      if (tracked && !isTerminal(tracked)) return; // the fast poller covers it
      api
        .seasonStatus(props.account, props.season)
        .then((fresh) => {
          status.value = fresh;
          if (activeRunOf(fresh.runs)) setLiveState(fresh);
        })
        .catch(() => undefined); // offline/blip: the next tick tries again
    }, 10000);
    return () => window.clearInterval(id);
  }, [props.account, props.season, status, setLiveState]);

  /** Wait until run *id* reaches a terminal state by polling the server
   *  directly. The live status signal cannot drive this: App keys SeasonView
   *  by account/season, so navigating away mid-chain remounts a fresh instance
   *  and the OLD signal freezes (its poller stopped on unmount) - a signal-
   *  driven wait would burn the whole deadline and hand the chain a stale
   *  non-terminal state. Fetch errors are tolerated: the next tick retries. */
  const settleRun = useCallback(async (runId: string): Promise<RunStatus> => {
    const deadline = Date.now() + 3 * 60 * 60 * 1000; // give up after ~3h
    let last: RunStatus | undefined;
    while (Date.now() < deadline) {
      try {
        const run = await api.run(runId);
        last = run;
        if (isTerminal(run)) return run;
      } catch {
        // transient fetch failure: keep waiting, the deadline still applies
      }
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
    return (
      last ?? {
        id: runId,
        workflow: "",
        account: "",
        season: "",
        status: "lost",
        started_at: "",
        finished_at: "",
        error: "timed out",
      }
    );
  }, []);

  const s = status.value;

  if (statusError.value && !s) {
    return (
      <Card>
        <ErrorText error={statusError.value} />
        <button class="ico-btn" onClick={reload}>
          <Icon glyph={Ico.refresh} />
          retry
        </button>
      </Card>
    );
  }
  if (!s) return <p class="muted">loading season…</p>;

  const pipes = pipelineFor(s);
  const story = s.mode === "story";
  // tabs that do not exist for THIS season fall back to the workspace: a
  // stale URL deep link on audio/asr (story) or init (audio) would otherwise
  // render a tab built around the wrong mode's data
  const missingTab = story ? urlTab === "audio" || urlTab === "asr" : urlTab === "init";
  const tab: Tab = missingTab ? "workspace" : urlTab;
  const tabs: { id: Tab; label: string; icon: string }[] = [
    { id: "workspace", label: "workspace", icon: Ico.home },
    // story seasons have no song: the init plan card replaces the audio/asr tabs
    ...(story ? [{ id: "init" as Tab, label: "init", icon: Ico.robot }] : []),
    ...(story
      ? []
      : [
          { id: "audio" as Tab, label: "audio", icon: Ico.music },
          { id: "asr" as Tab, label: "asr", icon: Ico.microphone },
        ]),
    { id: "image", label: "image", icon: Ico.image },
    { id: "guides", label: "guides", icon: Ico.book },
    { id: "prompts", label: "prompts", icon: Ico.text },
    { id: "videos", label: "videos", icon: Ico.film },
    { id: "dlss", label: "dlss", icon: Ico.sparkles },
    { id: "watermark", label: "watermark", icon: Ico.water },
  ];
  const sideTabs: { id: Tab; label: string; icon: string }[] = [
    { id: "runs", label: "history", icon: Ico.history },
    { id: "artifacts", label: "artifacts", icon: Ico.folder },
  ];
  const doneSteps = pipes.filter((w) => stepDone(s, w)).length;

  return (
    <>
      <div class="season-head">
        <h2>
          {props.account} / {props.season}
        </h2>
        <span class="muted">
          {doneSteps}/{pipes.length} pipeline steps · {videosDone(s)}/{s.episodes.length} videos
          ready
        </span>
        <span class="head-side">
          {sideTabs.map((t) => (
            <button
              key={t.id}
              type="button"
              aria-selected={t.id === tab}
              class={`ico-btn head-btn ${t.id === tab ? "active" : ""}`}
              onClick={() => openSeasonTab(t.id)}
            >
              <Icon glyph={t.icon} />
              {t.label}
            </button>
          ))}
        </span>
      </div>
      {statusError.value ? <ErrorText error={statusError.value} /> : null}
      <div class="seg" role="tablist">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={t.id === tab}
            class={`ico-btn ${t.id === tab ? "active" : ""}`}
            onClick={() => openSeasonTab(t.id)}
          >
            <Icon glyph={t.icon} />
            {t.label}
          </button>
        ))}
      </div>
      {tab === "workspace" ? (
        <WorkspaceTab
          status={s}
          reload={reload}
          settleRun={settleRun}
          liveRun={liveRun.value}
          liveLog={liveLog.value}
          liveTruncated={liveTruncated.value}
          setLiveRun={setLiveRun}
        />
      ) : null}
      {tab === "init" ? <InitTab status={s} reload={reload} /> : null}
      {tab === "audio" ? <AudioTab status={s} /> : null}
      {tab === "asr" ? <AsrTab status={s} /> : null}
      {tab === "image" ? <ImageTab status={s} /> : null}
      {tab === "guides" ? (
        <GuidesTab
          status={s}
          reload={reload}
          liveRun={liveRun.value}
          setLiveRun={setLiveRun}
        />
      ) : null}
      {tab === "prompts" ? (
        <PromptsTab
          status={s}
          reload={reload}
          liveRun={liveRun.value}
          setLiveRun={setLiveRun}
        />
      ) : null}
      {tab === "videos" ? (
        <VideosTab
          status={s}
          reload={reload}
          liveRun={liveRun.value}
          setLiveRun={setLiveRun}
        />
      ) : null}
      {tab === "dlss" ? (
        <DlssTab
          status={s}
          reload={reload}
          liveRun={liveRun.value}
          setLiveRun={setLiveRun}
        />
      ) : null}
      {tab === "watermark" ? (
        <WatermarkTab
          status={s}
          reload={reload}
          liveRun={liveRun.value}
          setLiveRun={setLiveRun}
        />
      ) : null}
      {tab === "runs" ? <RunsTab status={s} /> : null}
      {tab === "artifacts" ? <ArtifactsTab status={s} /> : null}
    </>
  );
}

function WorkspaceTab(props: {
  status: SeasonStatus;
  reload: () => void;
  /** Wait out a started run to its terminal state (reads the live status in
   *  SeasonView; a captured props snapshot would go stale). */
  settleRun: (runId: string) => Promise<RunStatus>;
  liveRun: RunStatus | null;
  liveLog: string;
  liveTruncated: boolean;
  setLiveRun: (r: RunStatus | null) => void;
}) {
  const s = props.status;
  const pipes = pipelineFor(s);
  const [include, setInclude] = useState<Record<string, boolean>>({});
  const allIncluded = pipes.every((w) => include[w]);
  const anyIncluded = pipes.some((w) => include[w]);
  const [force, setForce] = useState(false);
  const [preview, setPreview] = useState(false);
  const [compress, setCompress] = useState(true); // on by default
  const [refAudio, setRefAudio] = useState(true); // on by default
  const [align, setAlign] = useState(true); // on by default
  const [useLyrics, setUseLyrics] = useState(true); // on by default
  const [refVocals, setRefVocals] = useState(true); // on by default
  const [episodes, setEpisodes] = useState("");
  // chain state lives in module-scope signals scoped to this season (above),
  // so its busy/failed display survives a mid-chain tab switch
  const chainMine = `${s.account}/${s.season}`;
  const busy = chainBusy.value && chainOwner.value === chainMine;
  const current = chainOwner.value === chainMine ? chainCurrent.value : "";
  const failed = chainOwner.value === chainMine ? chainFailed.value : "";
  const activeRun = props.liveRun;
  const logText = props.liveLog;
  const logTruncated = props.liveTruncated;
  const logRef = useRef<HTMLDivElement>(null);
  const [stickToTail, setStickToTail] = useState(true);
  const hasLog = Boolean(logText);

  // the run-log progress block: while THIS tab's chain is running, the overall
  // bar combines every selected workflow (completed tasks + the running one's
  // live fraction); a lone run (redone from another tab, or adopted) is its
  // own only task, so both bars mirror it
  const chainTasks = busy && chainSteps.value.length ? chainSteps.value : [];
  const runTasks = chainTasks.length ? chainTasks : activeRun ? [activeRun.workflow] : [];
  const runCompleted = busy ? chainDone.value : 0;

  // autoscroll to the newest line while the log keeps its scroll pinned at
  // the bottom; scrolling up (e.g. to read an error) stops the autoscroll
  useEffect(() => {
    if (stickToTail) logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [logText, stickToTail]);

  function onLogScroll() {
    const el = logRef.current;
    if (!el) return;
    setStickToTail(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
  }

  /** Ask the server to abort the active run; the poll/SSE picks the terminal
   *  status up on its own tick. */
  async function stopRun() {
    if (!activeRun) return;
    try {
      const stopped = await api.cancelRun(activeRun.id);
      props.setLiveRun({ ...stopped });
    } catch {
      // the run may have finished already: the next tick resolves the state
    }
  }

  async function runSelected() {
    const steps = pipes.filter((w) => include[w]);
    if (!steps.length) return;
    setChainState({ owner: chainMine, busy: true, failed: "", steps, completed: 0 });
    setStickToTail(true);
    try {
      for (const [idx, step] of steps.entries()) {
        setChainState({ current: step });
        const run0 = await api.startRun(s.account, s.season, {
          workflow: step,
          force,
          preview,
          no_compress: !compress,
          ref_audio: refAudio,
          align,
          use_lyrics: useLyrics,
          ref_vocals: refVocals,
          episodes,
        });
        // SeasonView takes the run over: its live-run poller (status ticks,
        // progress bar, log tailing) is attached by the setLiveRun signal, so
        // switching tabs mid-run keeps the progress bar. Wait out this run and
        // chain the next selected step once it settles.
        props.setLiveRun(run0);
        const final = await props.settleRun(run0.id);
        props.reload();
        if (final.status !== "succeeded") {
          setChainState({ failed: `${step}: ${final.error || final.status}` });
          break;
        }
        // the overall bar counts this task as fully done before the next starts
        setChainState({ completed: idx + 1 });
      }
    } catch (err) {
      setChainState({ failed: (err as Error).message });
    } finally {
      setChainState({ busy: false, current: "" });
      props.reload();
    }
  }

  return (
    <>
      <Card title="pipeline" class="pipeline">
        {/* the steps never sit comfortably on one line: they wrap into at most
            two BALANCED rows (8 steps -> 4+4, 9 -> 5+4), connector lines kept
            inside rows only (see the .step-wrap-odd rule). Step count depends
            on the season mode. */}
        {(() => {
          const per = Math.ceil(pipes.length / 2);
          const rows: Workflow[][] = [];
          for (let i = 0; i < pipes.length; i += per) rows.push(pipes.slice(i, i + per));
          return rows.map((row, rowIndex) => (
            <ol
              class="stepper"
              aria-label={`pipeline steps ${rowIndex * per + 1}-${rowIndex * per + row.length} — click a step to include it in the next run`}
              key={rowIndex}
            >
            {row.map((step) => {
              const done = stepDone(s, step);
              const sel = Boolean(include[step]);
              return (
                <li
                  key={step}
                  class={`step${done ? " done" : ""}${sel ? " included" : ""}${
                    rowIndex > 0 ? " step-wrap-odd" : ""
                  }`}
                >
                    {/* the step itself is the include toggle: the node + name
                        button flips this workflow in/out of the next run */}
                    <button
                      type="button"
                      class="step-toggle"
                      aria-pressed={sel}
                      title={`${sel ? "remove from" : "add to"} the next run${
                        done ? "\nalready done" : ""
                      }\n${INCLUDE_TITLES[step]}`}
                      onClick={() => setInclude({ ...include, [step]: !sel })}
                    >
                      <span class="step-node" aria-hidden="true">
                        <Icon glyph={WORKFLOW_ICONS[step]} />
                      </span>
                      <span class="step-name">{step}</span>
                    </button>
                    <span class="step-stages">
                      {stagesFor(s, step).map((stage, i) => (
                        <span class={`step-stage stage-${stage.kind}`} key={i}>
                          <span class="stage-kind" aria-hidden="true">{stage.kind}</span>
                          {stage.label}
                        </span>
                      ))}
                    </span>
                  </li>
                );
              })}
            </ol>
          ));
        })()}
      </Card>
      <Card title="run" icon={<Icon glyph={Ico.play} />}>
        <div class="field-row" style={{ marginTop: "8px" }}>
          <TextField
            label="episodes filter (video)"
            placeholder="e01,e02"
            value={episodes}
            onInput={setEpisodes}
          />
        </div>
        {/* the selection echo is a second control surface: every workflow as a
            toggle pill, in sync with the pipeline stepper (two-way toggle) */}
        <div class="row run-summary" style={{ marginTop: "8px" }}>
          <b>run:</b>
          {pipes.map((w) => {
            const on = Boolean(include[w]);
            return (
              <button
                type="button"
                class={`run-pill${on ? " on" : ""}`}
                aria-pressed={on}
                title={`${on ? "remove from" : "add to"} the next run\n${INCLUDE_TITLES[w]}`}
                key={w}
                onClick={() => setInclude({ ...include, [w]: !on })}
              >
                {w}
              </button>
            );
          })}
          <span class="run-summary-actions">
            <button
              class="small"
              type="button"
              disabled={allIncluded}
              title="include every workflow"
              onClick={() =>
                setInclude(Object.fromEntries(pipes.map((w) => [w, true])))
              }
            >
              all
            </button>
            <button
              class="small"
              type="button"
              disabled={!anyIncluded}
              title="clear the selection"
              onClick={() => setInclude({})}
            >
              none
            </button>
          </span>
        </div>
        <details class="adv-opts">
          <summary>advanced options</summary>
          <div class="row" style={{ marginTop: "8px" }}>
          <CheckField
            label="force"
            title="Regenerate artifacts that already exist instead of reusing them (applies to the selected workflows)"
            checked={force}
            onChange={setForce}
          />
          <CheckField
            label="preview"
            title="Video only: render just e01 at 480p as a cheap look at the style before spending credits on all episodes (conflicts with the episodes filter)"
            checked={preview}
            onChange={setPreview}
          />
          <CheckField
            label="compress"
            title="Finalize only: re-encode the finished videos to shrink them for social upload; off re-muxes the renders without re-encoding"
            checked={compress}
            onChange={setCompress}
          />
          {s.mode === "story" ? null : (
            <>
              <CheckField
                label="ref-audio"
                title="Prompts/video: send each episode's original song segment to the provider as a reference audio, so prompts can reference it via @sound"
                checked={refAudio}
                onChange={setRefAudio}
              />
              <CheckField
                label="asr-align"
                title="ASR only: extra word-level alignment pass with the qwen3 forced-aligner for precise lyric timestamps (used by the prompts workflow lyric cues)"
                checked={align}
                onChange={setAlign}
              />
              <CheckField
                label="use-lyrics"
                title="Prompts only: feed the extracted lyrics into the prompts as story/lip-sync cues; off ignores them entirely"
                checked={useLyrics}
                onChange={setUseLyrics}
              />
              <CheckField
                label="ref-vocals"
                title="Prompts/video: send the vocals-only stem to the provider as a second reference audio (@vocals) so characters lip-sync to the real singer"
                checked={refVocals}
                onChange={setRefVocals}
              />
            </>
          )}
          </div>
        </details>
        <div class="row" style={{ marginTop: "12px" }}>
          <button class="accent big ico-btn" disabled={busy || !anyIncluded} onClick={runSelected}>
            <Icon glyph={busy ? Ico.sync : Ico.play} />
            {busy ? `running ${current}…` : "run"}
          </button>
          {/* stop lives next to run: dark magenta while a run is in flight,
              plain gray (disabled) when nothing is running. It gates on the
              live run, not on `busy`: runs adopted from another tab (or an
              earlier session) are stoppable here too. */}
          <button
            class="stop big ico-btn"
            type="button"
            disabled={!activeRun || isTerminal(activeRun)}
            title="Stop after the current provider call finishes; no further steps are submitted"
            onClick={() => void stopRun()}
          >
            stop
          </button>
        </div>
        <p class="muted">
          Runs the selected workflows in chain order<br />
          <b>{pipes.join(" → ")}</b><br />
          a failed step stops the chain (fix, then run again to resume)<br />
          Steps already completed are skipped fast by the workflows.
        </p>
        <ErrorText error={failed} />
        {activeRun ? (
          <p class="muted">
            run {activeRun.id}: <Badge state={activeRun.status} /> {activeRun.error}
          </p>
        ) : null}
      </Card>
      <QueueCard
        account={s.account}
        season={s.season}
        include={include}
        pipeline={pipes}
        options={{
          force,
          preview,
          no_compress: !compress,
          refAudio,
          align,
          useLyrics,
          refVocals,
          episodes,
        }}
      />
      {/* while a run is active (or right after it) the log pane takes the
          page and the housekeeping cards step aside - seeing the workflow
          progress matters more than config/export/delete */}
      {busy || hasLog ? (
        <Card title="run log" icon={<Icon glyph={Ico.file} />}>
          <div class="run-log-head">
            <span class="muted">
              {activeRun ? (
                <>
                  current step: <b>{activeRun.workflow}</b> · run {activeRun.id}
                  {" — "}
                  <Badge state={activeRun.status} />
                </>
              ) : (
                "the last run"
              )}
              {logTruncated ? " (showing the server-side tail)" : ""}
            </span>
            <label class="run-log-stick">
              <input
                type="checkbox"
                checked={stickToTail}
                onChange={(e) => setStickToTail((e.target as HTMLInputElement).checked)}
              />
              follow
            </label>
          </div>
          {runTasks.length ? (
            <RunLogProgress tasks={runTasks} completed={runCompleted} run={activeRun} busy={busy} />
          ) : null}
          <div ref={logRef} class="textpanel runlog" onScroll={onLogScroll} tabIndex={0}>
            <pre>{logText || (busy ? "waiting for the first lines…" : "(no log captured)")}</pre>
          </div>
        </Card>
      ) : null}
      {!busy ? (
        <>
          <CopyExportCard account={s.account} season={s.season} reload={props.reload} />
          <DeleteSeasonCard account={s.account} season={s.season} />
        </>
      ) : null}
    </>
  );
}

/** Progress bar for the workflow currently running: the server reports the
 *  planned step count and the completed steps (app/progress.py); this renders
 *  it as a deterministic bar with the current step label. */
/**
 * Global work queue: queue units built from the current selection (any
 * account/season, not just this one) and drain them serially with "run".
 * Queue state lives server-side (in-memory), so every view sees the same
 * queue; this card polls it and offers per-row remove/run controls.
 */
function QueueCard(props: {
  account: string;
  season: string;
  include: Record<string, boolean>;
  /** the season's pipeline in order: the queue drains serially, so the selected
   *  steps must be enqueued in PIPELINE order, not in the order the pills
   *  happened to be clicked */
  pipeline: Workflow[];
  options: {
    force: boolean;
    preview: boolean;
    no_compress: boolean;
    refAudio: boolean;
    align: boolean;
    useLyrics: boolean;
    refVocals: boolean;
    episodes: string;
  };
}) {
  const [items, setItems] = useState<QueueItem[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // poll while mounted: the queue drains in the background and other tabs'
  // actions change it too
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const next = await api.queue();
        if (alive) setItems(next);
      } catch (err) {
        if (alive) setError((err as Error).message);
      }
    };
    void tick();
    const id = setInterval(() => void tick(), 2500);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, []);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    try {
      await fn();
      setItems(await api.queue());
      setError("");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function enqueueSelected() {
    const steps = props.pipeline.filter((w) => props.include[w]);
    if (!steps.length) return;
    void act(async () => {
      for (const w of steps) {
        await api.queueAdd({
          account: props.account,
          season: props.season,
          options: {
            workflow: w,
            force: props.options.force,
            preview: props.options.preview,
            no_compress: props.options.no_compress,
            ref_audio: props.options.refAudio,
            align: props.options.align,
            use_lyrics: props.options.useLyrics,
            ref_vocals: props.options.refVocals,
            episodes: props.options.episodes,
          },
        });
      }
    });
  }

  const anyPending = items.some((i) => i.status === "pending");
  const anyRunning = items.some((i) => i.status === "running");

  return (
    <Card title="queue" icon={<Icon glyph={Ico.history} />}>
      <div class="row" style={{ marginTop: "8px" }}>
        <button
          class="accent big ico-btn"
          type="button"
          disabled={busy || !anyPending || anyRunning}
          title="Execute every queued work unit, one at a time, in queue order"
          onClick={() => void act(() => api.queueRun())}
        >
          <Icon glyph={Ico.play} />
          run
        </button>
        <button
          class="big ico-btn"
          type="button"
          disabled={busy || !Object.values(props.include).includes(true)}
          title="Add the run section's selected workflows (with its options) to the queue"
          onClick={enqueueSelected}
        >
          <Icon glyph={Ico.history} />
          queue
        </button>
        <button
          class="big ico-btn"
          type="button"
          disabled={busy || items.length === 0}
          title="Clear the queue (an in-flight run finishes)"
          onClick={() => void act(() => api.queueClear())}
        >
          clear
        </button>
      </div>
      {items.length === 0 ? (
        <p class="muted" style={{ marginTop: "8px" }}>
          queue empty — select workflows above and press “queue”, then “run” here
          (or from any season) to execute them.
        </p>
      ) : (
        <table class="video-table" style={{ marginTop: "8px" }}>
          <thead>
            <tr>
              <th>project</th>
              <th>workflow</th>
              <th>status</th>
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
                <td class="row-actions">
                  {i.status === "pending" ? (
                    <>
                      <button
                        class="small"
                        type="button"
                        disabled={busy || anyRunning}
                        title="Run this item now"
                        onClick={() => void act(() => api.queueRunItem(i.id))}
                      >
                        run
                      </button>
                      <button
                        class="small"
                        type="button"
                        disabled={busy}
                        title="Remove from the queue"
                        onClick={() => void act(() => api.queueRemove(i.id))}
                      >
                        remove
                      </button>
                    </>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <ErrorText error={error} />
    </Card>
  );
}

function RunProgressBar(props: { progress: RunProgress }) {
  const { done, total, label, detail } = props.progress;
  // `detail` is the intra-step fraction of the current step (tela serve jobs
  // report a live percentage); it smooths the bar between step completions
  const eff = Math.min(total, done + (detail ?? 0));
  const pct = total > 0 ? Math.min(100, Math.round((eff / total) * 100)) : 0;
  return (
    <div class="run-progress">
      <div
        class="run-progress-track"
        role="progressbar"
        aria-valuemin={0}
        aria-valuenow={eff}
        aria-valuemax={total}
      >
        <div class="run-progress-fill" style={{ width: `${pct}%` }} />
      </div>
      <span class="run-progress-label">
        {done}/{total}
        {label ? ` — ${label}` : ""}
      </span>
    </div>
  );
}

/** Run-log card progress block: an "overall" bar across the whole run chain
 *  (all selected workflows combined) plus an individual bar for the running
 *  task, which advances with the run's own step reports - and, for tela
 *  renders, smoothly with the job's live intra-job percentage (`detail`).
 *  With no chain the single task's progress mirrors onto both bars; a task
 *  that ended successfully counts as complete. */
function RunLogProgress(props: { tasks: string[]; completed: number; run: RunStatus | null; busy: boolean }) {
  const prog = props.run?.progress ?? null;
  const succeededEnd = Boolean(props.run && isTerminal(props.run) && props.run.status === "succeeded");
  const taskFrac =
    prog && prog.total > 0
      ? Math.min(1, (prog.done + (prog.detail ?? 0)) / prog.total)
      : succeededEnd
        ? 1
        : 0;
  const overallFrac = props.tasks.length ? Math.min(1, (props.completed + taskFrac) / props.tasks.length) : 0;
  const overallPct = Math.round(overallFrac * 100);
  const taskPct = Math.round(taskFrac * 100);
  const currentName = props.run?.workflow || props.tasks[Math.min(props.completed, props.tasks.length - 1)] || "task";
  // the task row only makes sense while something is running or reporting:
  // a finished run with no progress record keeps the overall bar only
  const showTask = Boolean(prog) || props.busy;
  return (
    <div class="run-progress-block">
      <div class="run-progress">
        <span class="run-progress-name">overall</span>
        <div
          class="run-progress-track"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={overallPct}
          aria-label="overall run progress"
        >
          <div class="run-progress-fill" style={{ width: `${overallPct}%` }} />
        </div>
        <span class="run-progress-label">{overallPct}%</span>
      </div>
      {showTask ? (
        <div class="run-progress">
          <span class="run-progress-name">{currentName}</span>
          <div
            class="run-progress-track"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={taskPct}
            aria-label={`${currentName} progress`}
          >
            <div class="run-progress-fill" style={{ width: `${taskPct}%` }} />
          </div>
          <span class="run-progress-label">
            {prog ? `${prog.done}/${prog.total}${prog.label ? ` — ${prog.label}` : ""}` : "waiting…"}
          </span>
        </div>
      ) : null}
    </div>
  );
}

/** Season duplication + prompt/caption zip export (PLAN-UI phase 7). */
function CopyExportCard(props: { account: string; season: string; reload: () => void }) {
  const [target, setTarget] = useState("");
  const [copyAudio, setCopyAudio] = useState(false);
  const [copyVideo, setCopyVideo] = useState(false);
  const [busy, setBusy] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function downloadExport() {
    setExporting(true);
    setError("");
    setMessage("");
    try {
      // fetch with the bearer header instead of a plain <a download>, which
      // would 401 whenever SOCIALS_API_KEY is set (middleware protects /api/v1)
      const url = await api.fetchBlobUrl(api.exportUrl(props.account, props.season));
      const link = document.createElement("a");
      link.href = url;
      link.download = `${props.account}-${props.season}-export.zip`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setExporting(false);
    }
  }

  async function copy(e: Event) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await api.copySeason(props.account, props.season, {
        target,
        copy_audio: copyAudio,
        copy_video: copyVideo,
      });
      setMessage(res.message);
      props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="copy / export" icon={<Icon glyph={Ico.download} />}>
      <form onSubmit={copy}>
        <div class="field-row">
          <TextField label={`copy ${props.account}/${props.season} to season id`} value={target} onInput={setTarget} placeholder="s02" />
        </div>
        <div class="row">
          <CheckField label="copy audio (song + analysis)" checked={copyAudio} onChange={setCopyAudio} />
          <CheckField label="copy videos" checked={copyVideo} onChange={setCopyVideo} />
          <button class="accent ico-btn" type="submit" disabled={busy || !target}>
            <Icon glyph={Ico.copy} />
            {busy ? "copying…" : "copy season"}
          </button>
          <button type="button" class="ico-btn" onClick={downloadExport} disabled={busy || exporting}>
            <Icon glyph={Ico.download} />
            {exporting ? "exporting…" : "export prompts zip"}
          </button>
        </div>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </form>
    </Card>
  );
}

function DeleteSeasonCard(props: { account: string; season: string }) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState("");

  return (
    <Card title="danger zone" icon={<Icon glyph={Ico.trash} />}>
      {!confirming ? (
        <button class="danger ico-btn" onClick={() => setConfirming(true)}>
          <Icon glyph={Ico.trash} />
          delete season {props.account}/{props.season}
        </button>
      ) : (
        <>
          <p class="muted">
            Removes project/{props.account}/{props.season} completely (audio, prompts,
            images, videos). Type the season id to confirm.
          </p>
          <TypedConfirm
            expected={props.season}
            placeholder={`type ${props.season}`}
            onCancel={() => setConfirming(false)}
            onConfirm={async () => {
              try {
                await api.deleteSeason(props.account, props.season, props.season);
                openProjects();
              } catch (err) {
                setError((err as Error).message);
                setConfirming(false);
              }
            }}
          />
        </>
      )}
      <ErrorText error={error} />
    </Card>
  );
}

const PIPELINE_STEPS: Workflow[] = [
  "madmom",
  "audio",
  "asr",
  "image",
  "guides",
  "prompts",
  "caption",
  "video",
  "dlss",
  "finalize",
];

/** Story-mode pipeline: no song, so no madmom/audio/asr; init (deterministic
 *  re-tile) leads the chain. Captions and everything downstream are the same. */
const STORY_STEPS: Workflow[] = [
  "init",
  "image",
  "guides",
  "prompts",
  "caption",
  "video",
  "dlss",
  "finalize",
];

/** The pipeline steps for one season: the mode is locked at creation. */
function pipelineFor(s: SeasonStatus): Workflow[] {
  return s.mode === "story" ? STORY_STEPS : PIPELINE_STEPS;
}

/** A distinct glyph per workflow so pipeline pills tell them apart at a glance. */
export const WORKFLOW_ICONS: Record<Workflow, IcoGlyph> = {
  init: Ico.robot,
  madmom: Ico.wave,
  audio: Ico.music,
  asr: Ico.microphone,
  image: Ico.image,
  guides: Ico.book,
  prompts: Ico.text,
  caption: Ico.pencil,
  video: Ico.film,
  dlss: Ico.sparkles,
  finalize: Ico.fileVideo,
};

const INCLUDE_TITLES: Record<Workflow, string> = {
  init:
    "Deterministically re-tile the season workspace: refresh the folder tree and rewrite the episode timeline (audio: cut from the song; story: derived from total duration / episode duration) without touching any generated content",
  madmom:
    "Deterministic timing telemetry on the season song: beats, downbeats, bpm and drop detection; merged into the prompts insights; skipped when the current analysis is already there",
  audio:
    "Analyze the season song: loudness, energy, detected cuts/segments; episode boundaries and the insights.json insights used by later steps (run this first)",
  asr: "Separate vocals with demucs and extract lyrics (qwen3-asr); with asr-align also runs word-level alignment used by the prompts lyric cues",
  image:
    "LLM analysis of the character/style images into character.json + style.json bibles that the prompts reference; skipped when both already exist",
  guides:
    "Generate the season series bible and the per-episode guidelines (prompt/<season>-summary.json + -<episode>-summary.json), rolling and baking the per-episode tweak values; the guidelines are editable before prompts run",
  prompts:
    "Generate the per-episode video prompt files (prompt/<season>-<episode>.txt) from the guides, song analysis, character/style bibles, season config hints and lyrics",
  caption:
    "Write the per-episode social media caption/post files from the generated prompts; needs the prompt files to exist",
  video:
    "Generate the episode videos with the provider; honors the episodes filter and preview",
  dlss:
    "Enhance the raw renders with the dlss pipeline: the operation chain (neural render denoise/sharpen, frame generation, super-resolution upscaling) comes from the dlss tab; enhanced renders replace the raw files in place before finalize",
  finalize:
    "Post-process the generated renders: burn the season watermark when enabled, re-mux the original song audio onto each episode, compress with the configured codec, and concatenate the full-season video; honors the episodes filter",
};

/** Where each stage runs: local machine (CPU), local GPU model, an LLM/VLM
 *  API, or the paid media provider. */
type StageKind = "local" | "gpu" | "llm" | "vlm" | "provider";

/** The stages each pipeline step runs, shown under the step in the run
 *  stepper — one line per stage, in run order. Labels stay short so the line
 *  never wraps. */
const STEP_STAGES: Record<Workflow, Array<{ kind: StageKind; label: string }>> = {
  init: [
    { kind: "local", label: "folder tree" },
    { kind: "local", label: "episode timeline" },
  ],
  madmom: [
    { kind: "local", label: "madmom pass" },
    { kind: "local", label: "beats / bpm / drops" },
  ],
  audio: [
    { kind: "local", label: "spectrograms" },
    { kind: "local", label: "ffmpeg cuts" },
    { kind: "vlm", label: "song insights" },
    { kind: "llm", label: "episode split" },
    { kind: "local", label: "segments cuts" },
  ],
  asr: [
    // demucs and qwen3-asr are local torch models; the device comes from the
    // shared compute setting (cuda when available, else CPU)
    { kind: "gpu", label: "demucs split" },
    { kind: "gpu", label: "lyrics extraction" },
    { kind: "gpu", label: "lyrics alignment" },
    { kind: "local", label: "demucs cuts" },
  ],
  image: [
    { kind: "vlm", label: "character analysis" },
    { kind: "vlm", label: "style analysis" },
  ],
  guides: [
    { kind: "llm", label: "season bible" },
    { kind: "llm", label: "episode guidelines" },
  ],
  prompts: [
    // the lyric-cue cleanup (dangling-fragment trim + dedupe) runs locally
    // on every prompts run, before the LLM call; the warn-only post-check
    // (starts at 0, gapless cuts, in-bounds cues) runs after each generation
    { kind: "local", label: "cue cleanup" },
    { kind: "llm", label: "episode prompts" },
    { kind: "local", label: "plan validate" },
  ],
  caption: [{ kind: "llm", label: "social captions" }],
  video: [{ kind: "provider", label: "render episodes" }],
  dlss: [
    // replaced at render time by stagesFor: the chain really runs in the
    // season config's dlss_ops order, not this fixed guess
    { kind: "gpu", label: "neural render" },
    { kind: "gpu", label: "frame gen" },
    { kind: "gpu", label: "superres" },
  ],
  finalize: [
    { kind: "local", label: "watermark" },
    { kind: "local", label: "re-mux audio" },
    { kind: "local", label: "compress" },
    { kind: "local", label: "concatenate" },
  ],
};

/** The stage lines for one pipeline step. The dlss chain runs in the order
 *  of the season config's ops string (n/f/s, no repeats), so its lines are
 *  built from the live status; every other step is the static list. */
export function stagesFor(s: SeasonStatus, step: Workflow) {
  if (step !== "dlss") return STEP_STAGES[step];
  const names: Record<string, string> = {
    n: "neural render",
    f: "frame gen",
    s: "superres",
  };
  // a server older than the field simply reports the default chain
  return [...(s.dlss_ops ?? "nsf")]
    .filter((op) => names[op])
    .map((op) => ({ kind: "gpu" as StageKind, label: names[op] }));
}

/** mm:ss with one decimal, e.g. 0:07.3 / 2:03.4 */
function stamp(seconds: unknown): string {
  const value = typeof seconds === "number" ? seconds : Number(seconds) || 0;
  // round to tenths FIRST: 59.97 must render 1:00.0, never "0:60.0"
  const tenths = Math.round(value * 10);
  const m = Math.floor(tenths / 600);
  const rest = (tenths - m * 600) / 10;
  return `${m}:${rest.toFixed(1).padStart(4, "0")}`;
}

/** The episode's manifest video finished AND its file exists in the on-disk
 *  videos list; the manifest alone can claim a deleted file. */
function videoReady(s: SeasonStatus, ep: SeasonStatus["episodes"][number]): boolean {
  const v = (ep.video ?? {}) as Record<string, unknown>;
  if (v.status !== "completed") return false;
  const file = typeof v.file === "string" ? v.file : "";
  return Boolean(file) && s.videos.some((candidate) => candidate.name === file);
}

/** Episodes with a finished AND existing video file. */
function videosDone(s: SeasonStatus): number {
  return s.episodes.filter((ep) => videoReady(s, ep)).length;
}

/** The episode's provider generation finished (the manifest is the record;
 *  the raw render lands outside the videos list until finalize delivers it). */
function videoGenerated(
  ep: SeasonStatus["episodes"][number],
): boolean {
  const v = (ep.video ?? {}) as Record<string, unknown>;
  return v.status === "completed";
}

/** Generation finished AND the finalized (compressed) file exists.
 *  compress "skipped" counts too: a no-compress finalize re-muxes the song
 *  audio and delivers the file without re-encoding it. */
function videoFinalized(
  s: SeasonStatus,
  ep: SeasonStatus["episodes"][number],
): boolean {
  const v = (ep.video ?? {}) as Record<string, unknown>;
  if (v.status !== "completed") return false;
  if (v.compress !== "done" && v.compress !== "skipped") return false;
  const file = typeof v.file === "string" ? v.file : "";
  return Boolean(file) && s.videos.some((candidate) => candidate.name === file);
}

/** Step completion derived from the season status (PLAN-UI phase 5). */
export function stepDone(s: SeasonStatus, step: Workflow): boolean {
  switch (step) {
    case "init":
      // story only: the deterministic re-tile is done while the stored
      // timeline already carries every derived episode
      return (
        s.mode === "story" &&
        s.story_total_duration > 0 &&
        s.episode_duration > 0 &&
        s.episodes.length >= Math.ceil(s.story_total_duration / s.episode_duration)
      );
    case "madmom":
      return s.madmom_exists;
    case "audio":
      return s.analysis_exists;
    case "asr":
      return s.asr_exists;
    case "image":
      // the character bible is the required artifact (prompts fail without
      // it); the style bible is optional (skipped when no style image)
      return Boolean(s.image_analysis.character);
    case "guides":
      return s.guides_exist;
    case "prompts":
      return s.prompts_exist;
    case "caption":
      return s.captions_exist;
    case "video":
      return s.episodes.length > 0 && s.episodes.every((ep) => videoGenerated(ep));
    case "dlss":
      // an empty dlss_ops chain disables the step server-side ("nothing to
      // do"): with the videos generated there is nothing left to enhance, so
      // the step counts as done without any sidecar
      if (!(s.dlss_ops ?? "nsf"))
        return s.episodes.length > 0 && s.episodes.every((ep) => videoGenerated(ep));
      return (
        s.episodes.length > 0 &&
        s.episodes.every((ep) => videoGenerated(ep) && ep.dlss_exists)
      );
    case "finalize":
      return s.episodes.length > 0 && s.episodes.every((ep) => videoFinalized(s, ep));
  }
}

function ConfigCard(props: { account: string; season: string }) {
  // episodes/duration are decided once in the new-project workflow; this
  // card edits the provider settings only
  const [config, setConfig] = useState<SeasonConfig | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  // checkpoint/lora dropdown listings from the selected models folder; the
  // stored values are merged in so an off-folder value never disappears
  const telaCatalog = useTelaCatalog(config?.tela_models_dir ?? "");
  const loraSpec = splitLoraSpec(config?.tela_lora ?? "");

  useEffect(() => {
    api
      .getSeasonConfig(props.account, props.season)
      .then(setConfig)
      .catch((err: Error) => setError(err.message));
  }, [props.account, props.season]);

  if (!config) return <ErrorText error={error} />;

  function set<K extends keyof SeasonConfig>(key: K, value: SeasonConfig[K]) {
    setConfig({ ...(config as SeasonConfig), [key]: value });
  }

  async function save(e: Event) {
    e.preventDefault();
    setError("");
    setMessage("");
    const c = config as SeasonConfig;
    // validate the tela size knobs here: a 0/NaN from a cleared field would
    // otherwise 422 the WHOLE save (pydantic ge=64 / ge=1) and lose the edit
    if (
      c.tela_width < 64 ||
      c.tela_width > 8192 ||
      c.tela_height < 64 ||
      c.tela_height > 8192 ||
      c.tela_steps < 1 ||
      c.tela_steps > 64
    ) {
      setError("tela size must be 64-8192 px and steps 1-64");
      return;
    }
    setBusy(true);
    try {
      // partial PUT: only the keys this card owns survive, so a stale snapshot
      // of the rest of the config can never clobber newer server-side values
      const res = await api.putSeasonConfig(props.account, props.season, {
        provider: c.provider,
        provider_model: c.provider_model,
        resolution: c.resolution,
        aspect_ratio: c.aspect_ratio,
        video_backend: c.video_backend,
        tela_mode: c.tela_mode,
        tela_models_dir: c.tela_models_dir,
        tela_checkpoint: c.tela_checkpoint,
        tela_lora: c.tela_lora,
        tela_width: c.tela_width,
        tela_height: c.tela_height,
        tela_steps: c.tela_steps,
        tela_spark: c.tela_spark,
        tela_upscaler: c.tela_upscaler,
        tela_extra_args: c.tela_extra_args,
      });
      setMessage(res.message);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const local = (config.video_backend ?? "online") === "local";
  return (
    <Card title="provider" icon={<Icon glyph={Ico.cog} />}>
      <form onSubmit={save}>
        <div class="field">
          <label>render backend</label>
          <div class="mode-switch" role="group" aria-label="render backend">
            <button
              type="button"
              class={`mode-opt${local ? "" : " on"}`}
              aria-pressed={!local}
              title="render through the provider API"
              onClick={() => set("video_backend", "online")}
            >
              <Icon glyph={Ico.network} /> online
            </button>
            <button
              type="button"
              class={`mode-opt${local ? " on" : ""}`}
              aria-pressed={local}
              title="render locally with the tela binary"
              onClick={() => set("video_backend", "local")}
            >
              <Icon glyph={Ico.cog} /> local
            </button>
          </div>
        </div>
        {local ? (
          <>
            <div class="field">
              <label>local mode</label>
              <div class="mode-switch" role="group" aria-label="local mode">
                <button
                  type="button"
                  class={`mode-opt${config.tela_mode === "render" ? "" : " on"}`}
                  aria-pressed={config.tela_mode !== "render"}
                  title="boot a single tela serve daemon and submit every episode to it"
                  onClick={() => set("tela_mode", "serve")}
                >
                  <Icon glyph={Ico.cog} /> serve
                </button>
                <button
                  type="button"
                  class={`mode-opt${config.tela_mode === "render" ? " on" : ""}`}
                  aria-pressed={config.tela_mode === "render"}
                  title="run a separate tela render process for each episode"
                  onClick={() => set("tela_mode", "render")}
                >
                  <Icon glyph={Ico.video} /> render
                </button>
              </div>
            </div>
            <div class="field-row">
              <TextField label="provider" value="tela" onInput={() => undefined} disabled />
              <TextField
                label="model folder"
                value={config.tela_models_dir}
                onInput={(v) => set("tela_models_dir", v)}
                title="--models"
              />
            </div>
            <SelectField
              label="model"
              value={config.tela_checkpoint}
              options={[...new Set([...telaCatalog.models, config.tela_checkpoint])]}
              onInput={(v) => set("tela_checkpoint", v)}
              title="--checkpoint"
            />
            <SelectField
              label="lora"
              value={loraSpec.name}
              options={[...new Set([...telaCatalog.loras, loraSpec.name])]}
              onInput={(v) => set("tela_lora", v + loraSpec.suffix)}
              title="--lora"
            />
            <div class="tweak-row">
              <b>tela size</b>
              <RangeField
                label={`width ${config.tela_width}px`}
                min={384}
                max={1536}
                step={32}
                value={String(config.tela_width)}
                onInput={(v) => set("tela_width", Number(v) || 384)}
                title="--size width"
              />
              <RangeField
                label={`height ${config.tela_height}px`}
                min={384}
                max={1536}
                step={32}
                value={String(config.tela_height)}
                onInput={(v) => set("tela_height", Number(v) || 384)}
                title="--size height"
              />
              <span class="size-ratio">{aspectLabel(config.tela_width, config.tela_height)}</span>
            </div>
            <div class="field-row">
              <TextField
                label="steps"
                type="number"
                value={String(config.tela_steps)}
                onInput={(v) => set("tela_steps", Math.round(Number(v) || 0))}
                title="--steps"
              />
            </div>
            <div class="row">
              <CheckField
                label="spark"
                checked={config.tela_spark}
                onChange={(v) => set("tela_spark", v)}
                title="--spark"
              />
              <CheckField
                label="upscaler"
                checked={config.tela_upscaler}
                onChange={(v) => set("tela_upscaler", v)}
                title="relayvsr:x2 upscaler"
              />
            </div>
            <TextArea
              label="extra arguments"
              value={config.tela_extra_args}
              onInput={(v) => set("tela_extra_args", v)}
              placeholder="--flag value …"
              title="additional `tela render` flags appended verbatim"
            />
          </>
        ) : (
          <>
            <div class="field-row">
              <TextField label="provider" value={config.provider} onInput={(v) => set("provider", v)} />
              <TextField
                label="model"
                value={config.provider_model}
                onInput={(v) => set("provider_model", v)}
              />
            </div>
            <div class="field-row">
              <TextField
                label="resolution"
                value={config.resolution}
                onInput={(v) => set("resolution", v)}
              />
              <TextField
                label="aspect ratio"
                value={config.aspect_ratio}
                onInput={(v) => set("aspect_ratio", v)}
              />
            </div>
          </>
        )}
        <p class="muted">
          song: {config.song_file || "(none)"} · episodes: {config.episode_count} @ {stamp(config.episode_duration)}
        </p>
        <div class="row">
          <button class="accent ico-btn" type="submit" disabled={busy}>
            <Icon glyph={Ico.check} />
            {busy ? "saving…" : "save config"}
          </button>
        </div>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </form>
    </Card>
  );
}

/** Story-mode plan card (PLAN-9): shows the episode plan the season config
 *  derives (total duration / episode duration -> ceil, fixed at creation) and
 *  the timeline init writes, plus the deterministic re-tile run. */
function InitTab(props: { status: SeasonStatus; reload: () => void }) {
  const s = props.status;
  const total = s.story_total_duration;
  const dur = s.episode_duration;
  const count = total > 0 && dur > 0 ? Math.ceil(total / dur) : 0;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  async function retile() {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const run = await api.startRun(s.account, s.season, { workflow: "init" });
      setMessage(`re-tile started (run ${run.id}); it only refreshes the folder tree and the episode timeline`);
      props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="init" icon={<Icon glyph={Ico.robot} />}>
      <table class="kv">
        <tbody>
          <tr>
            <td>mode</td>
            <td>story (fixed at creation)</td>
          </tr>
          <tr>
            <td>total duration</td>
            <td class="mono">{stamp(total)}</td>
          </tr>
          <tr>
            <td>episode duration</td>
            <td class="mono">{stamp(dur)}</td>
          </tr>
          <tr>
            <td>episodes</td>
            <td class="mono">{count}</td>
          </tr>
        </tbody>
      </table>
      <p class="muted" style={{ margin: "14px 0 6px" }}>episode timeline</p>
      <table class="kv">
        <tbody>
          {Array.from({ length: count }, (_, i) => (
            <tr key={i}>
              <td>{`e${String(i + 1).padStart(2, "0")}`}</td>
              <td class="mono">
                {stamp(i * dur)} &rarr; {stamp((i + 1) * dur)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div class="row" style={{ marginTop: "12px" }}>
        <button class="ico-btn" type="button" disabled={busy} onClick={() => void retile()}>
          <Icon glyph={Ico.sync} />
          {busy ? "re-tiling…" : "re-tile workspace"}
        </button>
      </div>
      <ErrorText error={error} />
      {message ? <p class="muted">{message}</p> : null}
    </Card>
  );
}

function AudioTab(props: { status: SeasonStatus }) {
  const s = props.status;
  const [config, setConfig] = useState<SeasonConfig | null>(null);
  const [songInfo, setSongInfo] = useState<SongInfo | null>(null);
  const [infoError, setInfoError] = useState("");
  const [insights, setInsights] = useState<Record<string, unknown> | null>(null);
  const [insightsRaw, setInsightsRaw] = useState("");
  const [loudnorm, setLoudnorm] = useState<Record<string, unknown> | null>(null);
  const [beat, setBeat] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState("");
  const [src, setSrc] = useState("");
  const [audioError, setAudioError] = useState("");
  // custom transport state: the images are the seek bar, see SongTransport
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [playing, setPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [volume, setVolume] = useState(1);
  // episode whose span the user last clicked on the timeline (highlights it)
  const [selectedEp, setSelectedEp] = useState("");

  const songPath = config?.song_file ? `audio/${config.song_file}` : "";

  useEffect(() => {
    let cancelled = false;
    api
      .getSeasonConfig(s.account, s.season)
      .then((config) => {
        if (!cancelled) setConfig(config);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    api
      .getSongInfo(s.account, s.season)
      .then((info) => {
        if (!cancelled) setSongInfo(info);
      })
      .catch((err: Error) => {
        if (!cancelled) setInfoError(err.message);
      });
    api
      .artifactText(s.account, s.season, "audio/analysis/insights.json")
      .then((text) => {
        if (cancelled) return;
        try {
          setInsights(JSON.parse(text) as Record<string, unknown>);
        } catch {
          setInsightsRaw(text);
        }
      })
      .catch(() => undefined); // no insights yet: not an error state for this tab
    api
      .artifactText(s.account, s.season, "audio/analysis/loudnorm.json")
      .then((text) => {
        if (cancelled) return;
        try {
          setLoudnorm(JSON.parse(text) as Record<string, unknown>);
        } catch {
          /* ignore malformed loudness report */
        }
      })
      .catch(() => undefined);
    api
      .artifactText(s.account, s.season, "audio/analysis/madmom.json")
      .then((text) => {
        if (cancelled) return;
        try {
          setBeat(JSON.parse(text) as Record<string, unknown>);
        } catch {
          /* ignore malformed beat analysis */
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [s.account, s.season]);

  // rAF loop while playing: timeupdate only fires ~4x/s, the readout shows 0.1s
  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    const tick = () => {
      const el = audioRef.current;
      if (el) setCurrentTime(el.currentTime);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing]);

  const seekToFraction = (fraction: number) => {
    const el = audioRef.current;
    if (!el || !el.duration) return;
    const t = Math.min(1, Math.max(0, fraction)) * el.duration;
    el.currentTime = t;
    setCurrentTime(t);
  };

  /** an episode timeline segment: jump the song to the episode's start */
  const jumpToEpisode = (ep: SeasonStatus["episodes"][number]) => {
    setSelectedEp(ep.id);
    const el = audioRef.current;
    if (el) {
      el.currentTime = ep.start;
      setCurrentTime(ep.start);
    }
  };

  // blob-fetch so playback works under bearer auth (an <audio src> can't send headers)
  useEffect(() => {
    setSrc("");
    setAudioError("");
    if (!songPath) return;
    let objectUrl = "";
    let cancelled = false;
    api
      .fetchArtifactBlobUrl(s.account, s.season, songPath)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch((err: Error) => {
        if (!cancelled) setAudioError(err.message);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [songPath, s.account, s.season]);

  // the keyed <audio> element is recreated whenever src changes: re-apply the
  // slider volume so a song reload does not silently reset it to full while
  // the transport still shows the old value
  useEffect(() => {
    if (audioRef.current) audioRef.current.volume = volume;
  }, [src, volume]);

  if (!s.analysis_exists) {
    return (
      <Card title="audio" icon={<Icon glyph={Ico.music} />}>
        <p class="muted">
          no analysis yet — run “audio” in the workspace tab (or “madmom” to build beat
          analysis on its own).
        </p>
      </Card>
    );
  }

  return (
    <>
      <Card class="song-panel">
        <EpisodeTimeline episodes={s.episodes} selected={selectedEp} onSelect={jumpToEpisode} />
        {config?.song_file ? (
          <div class="song-card">
            <div class="song-main">
              <p class="muted">{config.song_file}</p>
              {audioError ? (
                <ErrorText error={audioError} />
              ) : src ? (
                <>
                  {/* hidden media element; the transport below + the images as seek bar */}
                  <audio
                    key={src}
                    ref={audioRef}
                    src={src}
                    preload="metadata"
                    style={{ display: "none" }}
                    onPlay={() => setPlaying(true)}
                    onPause={() => setPlaying(false)}
                    onEnded={() => setPlaying(false)}
                    onLoadedMetadata={(event) =>
                      setDuration(event.currentTarget.duration || 0)
                    }
                    onTimeUpdate={(event) => setCurrentTime(event.currentTarget.currentTime)}
                  />
                  <SongTransport
                    playing={playing}
                    currentTime={currentTime}
                    duration={duration}
                    volume={volume}
                    onToggle={() => {
                      const el = audioRef.current;
                      if (!el) return;
                      if (el.paused) void el.play();
                      else el.pause();
                    }}
                    onVolume={(v) => {
                      setVolume(v);
                      if (audioRef.current) audioRef.current.volume = v;
                    }}
                  />
                </>
              ) : (
                <p class="muted">loading song…</p>
              )}
            </div>
            <SongArtwork account={s.account} season={s.season} />
          </div>
        ) : (
          <p class="muted">song file not set in the season config.</p>
        )}
        <ErrorText error={error} />
      </Card>
      <AudioImagesCard
        status={s}
        currentTime={currentTime}
        duration={duration}
        onSeek={seekToFraction}
        sections={normalizeSections(insights)}
        bass={normalizeBass(insights)}
      />
      <SongInfoCard info={songInfo} error={infoError} />
      <SongMetaCard info={songInfo} />
      <Card title="analysis" icon={<Icon glyph={Ico.magnify} />}>
        {insights ? (
          <table class="kv">
            <tbody>
              {insights.genre ? (
                <tr>
                  <td>genre</td>
                  <td>{String(insights.genre)}</td>
                </tr>
              ) : null}
              {insights.mood ? (
                <tr>
                  <td>mood</td>
                  <td>{String(insights.mood)}</td>
                </tr>
              ) : null}
              {insights.tempo_bpm !== undefined ? (
                <tr>
                  <td>tempo</td>
                  <td class="mono">{String(insights.tempo_bpm)} bpm</td>
                </tr>
              ) : null}
              {insights.key ? (
                <tr>
                  <td>key</td>
                  <td>{String(insights.key)}</td>
                </tr>
              ) : null}
              {insights.energy !== undefined ? (
                <tr>
                  <td>energy</td>
                  <td class="mono">{String(insights.energy)} / 10</td>
                </tr>
              ) : null}
              {Array.isArray(insights.instrumentation) && insights.instrumentation.length > 0 ? (
                <tr>
                  <td>instrumentation</td>
                  <td>
                    {(insights.instrumentation as unknown[])
                      .map((item) => String(item))
                      .join(", ")}
                  </td>
                </tr>
              ) : null}
              {typeof insights.vocals === "object" && insights.vocals !== null ? (
                <tr>
                  <td>vocals</td>
                  <td>
                    {(() => {
                      const v = insights.vocals as Record<string, unknown>;
                      const style = typeof v.style === "string" ? v.style : "";
                      if (!v.present) return style ? `absent (${style})` : "absent";
                      return style ? `present — ${style}` : "present";
                    })()}
                  </td>
                </tr>
              ) : null}
              {typeof insights.time_signature === "string" && insights.time_signature ? (
                <tr>
                  <td>time signature</td>
                  <td>{insights.time_signature}</td>
                </tr>
              ) : null}
              {typeof insights.mix_character === "string" && insights.mix_character ? (
                <tr>
                  <td>mix character</td>
                  <td>{insights.mix_character}</td>
                </tr>
              ) : null}
              {Array.isArray(insights.sections) && insights.sections.length > 0 ? (
                <tr>
                  <td>sections</td>
                  <td>
                    <table class="kv">
                      <tbody>
                        {(insights.sections as Record<string, unknown>[]).map((section, i) => (
                          <tr key={i}>
                            <td>{String(section.label ?? "")}</td>
                            <td class="mono">
                              {stamp(section.start)}–{stamp(section.end)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        ) : insightsRaw ? (
          <div class="textpanel mono">{insightsRaw}</div>
        ) : (
          <p class="muted">
            no insights yet — rerun “audio” with --force to build the song analysis.
          </p>
        )}
      </Card>
      <Card title="loudness" icon={<Icon glyph={Ico.wave} />}>
        {loudnorm ? (
          <table class="kv">
            <tbody>
              <tr>
                <td>input loudness (LUFS-I)</td>
                <td class="mono">{strOr(loudnorm.input_i)}</td>
              </tr>
              <tr>
                <td>true peak (dBTP)</td>
                <td class="mono">{strOr(loudnorm.input_tp)}</td>
              </tr>
              <tr>
                <td>loudness range (LU)</td>
                <td class="mono">{strOr(loudnorm.input_lra)}</td>
              </tr>
              <tr>
                <td>output loudness (LUFS-I)</td>
                <td class="mono">{strOr(loudnorm.output_i)}</td>
              </tr>
              <tr>
                <td>true peak out (dBTP)</td>
                <td class="mono">{strOr(loudnorm.output_tp)}</td>
              </tr>
              <tr>
                <td>normalization</td>
                <td class="mono">{strOr(loudnorm.normalization_type)}</td>
              </tr>
            </tbody>
          </table>
        ) : (
          <p class="muted">no loudness report available.</p>
        )}
      </Card>
      <MeasuredCard insights={insights} />
      <BeatCard beat={beat} exists={s.madmom_exists} />
    </>
  );
}

/** madmom beat/downbeat analysis summary (audio/analysis/madmom.json). */
function BeatCard(props: { beat: Record<string, unknown> | null; exists: boolean }) {
  const b = props.beat;
  return (
    <Card title="beat analysis" icon={<Icon glyph={Ico.wave} />}>
      {props.exists && b ? (
        <table class="kv">
          <tbody>
            {typeof b.bpm === "number" ? (
              <tr>
                <td>tempo</td>
                <td class="mono">{b.bpm.toFixed(1)} bpm</td>
              </tr>
            ) : null}
            {typeof b.time_signature === "string" && b.time_signature ? (
              <tr>
                <td>time signature</td>
                <td>{b.time_signature}</td>
              </tr>
            ) : null}
            {typeof b.beats_per_bar === "number" && typeof b.bar_length_sec === "number" ? (
              <tr>
                <td>bars</td>
                <td class="mono">
                  {b.beats_per_bar} beats/bar · {b.bar_length_sec.toFixed(2)} s/bar
                </td>
              </tr>
            ) : null}
            {Array.isArray(b.downbeats) ? (
              <tr>
                <td>downbeats</td>
                <td class="mono">{b.downbeats.length}</td>
              </tr>
            ) : null}
            {typeof b.drop_time_sec === "number" ? (
              <tr>
                <td>drop</td>
                <td class="mono">
                  {stamp(b.drop_time_sec)}
                  {typeof b.drop_strength === "number"
                    ? ` · strength ${b.drop_strength.toFixed(2)}`
                    : ""}
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      ) : (
        <p class="muted">
          no beat analysis yet — run “madmom” to snap episode cuts to bar boundaries.
        </p>
      )}
    </Card>
  );
}

/** Basic technical facts about the song file (ffprobe). */
function SongInfoCard(props: { info: SongInfo | null; error: string }) {
  if (props.error) return <Card title="info" icon={<Icon glyph={Ico.text} />}><ErrorText error={props.error} /></Card>;
  const info = props.info;
  if (!info) return null;
  const rows: [string, string][] = [];
  if (info.format_name) rows.push(["container", info.format_name]);
  if (info.codec_name) rows.push(["codec", info.codec_name]);
  if (info.duration) rows.push(["duration", stamp(Number(info.duration))]);
  if (info.bit_rate) rows.push(["bitrate", `${Math.round(Number(info.bit_rate) / 1000)} kbps`]);
  if (info.sample_rate) rows.push(["sample rate", `${Number(info.sample_rate) / 1000} kHz`]);
  if (info.channels !== undefined)
    rows.push(["channels", `${info.channels} (${info.channel_layout || "?"})`]);
  if (info.bits_per_raw_sample) rows.push(["bit depth", info.bits_per_raw_sample]);
  if (info.size) rows.push(["file size", `${(Number(info.size) / (1024 * 1024)).toFixed(2)} MB`]);
  return (
    <Card title="info" icon={<Icon glyph={Ico.text} />}>
      <table class="kv">
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}>
              <td>{label}</td>
              <td class="mono">{value}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

/** Embedded container metadata tags (title/artist/album/...). */
function SongMetaCard(props: { info: SongInfo | null }) {
  const tags = props.info?.tags;
  return (
    <Card title="metadata" icon={<Icon glyph={Ico.file} />}>
      {tags && Object.keys(tags).length > 0 ? (
        <table class="kv">
          <tbody>
            {Object.entries(tags).map(([key, value]) => (
              <tr key={key}>
                <td>{key}</td>
                <td class="mono">{value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p class="muted">no embedded metadata tags.</p>
      )}
    </Card>
  );
}

/** Seconds as m:ss.d (0.1s precision) for the transport readout. */
function fmtPrecise(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) seconds = 0;
  const tenths = Math.round(seconds * 10);
  const total = Math.floor(tenths / 10);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}.${tenths % 10}`;
}

/** Play/pause + volume + precise elapsed/total, identical to the audio tab.
 * Seeking happens on the stem images / lyric words, never on this bar. */
function SongTransport(props: {
  playing: boolean;
  currentTime: number;
  duration: number;
  volume: number;
  onToggle: () => void;
  onVolume: (value: number) => void;
  hint?: string;
}) {
  return (
    <div class="transport">
      <button
        type="button"
        class="transport-play accent ico-btn"
        onClick={props.onToggle}
        aria-label={props.playing ? "pause" : "play"}
      >
        <Icon glyph={props.playing ? Ico.pause : Ico.play} />
        {props.playing ? "pause" : "play"}
      </button>
      <span class="transport-time mono">
        {fmtPrecise(props.currentTime)} / {fmtPrecise(props.duration)}
      </span>
      <label class="transport-volume">
        volume
        <input
          type="range"
          min={0}
          max={1}
          step={0.01}
          value={props.volume}
          onInput={(event) => props.onVolume(Number(event.currentTarget.value))}
        />
      </label>
      {props.hint ? <span class="muted">{props.hint}</span> : null}
    </div>
  );
}

/** The audio-analysis images the LLM is given (spectrograms + waveform).
 * They double as the seek bar: x is track time, click/drag moves the playhead.
 * Pitch/harmony facts ship as data (measurements → “measured music” rows),
 * not as a constant-Q image. */
const ANALYSIS_IMAGES: { name: string; label: string }[] = [
  { name: "wave.png", label: "waveform" },
  { name: "spec_full.png", label: "linear spectrogram" },
  { name: "spec_side.png", label: "side (L-R) spectrogram" },
];

/** A song section from insights.json, normalized to a usable [start, end]. */
type SongSection = { label: string; start: number; end: number };

/** One bass pitch-timeline bucket from measured.music.bass. */
type BassBucket = { start: number; end: number; pitchClass: string };

const BASS_NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];

/** Keep only well-formed bass timeline entries from the measured insights JSON. */
function normalizeBass(insights: Record<string, unknown> | null): BassBucket[] {
  const music = insights?.measured;
  const raw =
    music && typeof music === "object" && "music" in (music as Record<string, unknown>)
      ? (music as Record<string, unknown>).music
      : undefined;
  const items =
    raw && typeof raw === "object" && "bass" in (raw as Record<string, unknown>)
      ? (raw as Record<string, unknown>).bass
      : undefined;
  if (!Array.isArray(items)) return [];
  const out: BassBucket[] = [];
  for (const item of items) {
    if (typeof item !== "object" || item === null) continue;
    const entry = item as Record<string, unknown>;
    const start = Number(entry.start);
    const end = Number(entry.end);
    const note = typeof entry.pitch_class === "string" ? entry.pitch_class.trim() : "";
    if (!BASS_NOTE_NAMES.includes(note)) continue;
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
    out.push({ start, end, pitchClass: note });
  }
  return out;
}

/** Keep only well-formed sections from the LLM insights JSON. */
function normalizeSections(insights: Record<string, unknown> | null): SongSection[] {
  const raw = insights?.sections;
  if (!Array.isArray(raw)) return [];
  const out: SongSection[] = [];
  for (const item of raw) {
    if (typeof item !== "object" || item === null) continue;
    const entry = item as Record<string, unknown>;
    const start = Number(entry.start);
    const end = Number(entry.end);
    const label = typeof entry.label === "string" ? entry.label.trim().slice(0, 24) : "";
    if (!label || !Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
    out.push({ label, start, end });
  }
  return out;
}

function AudioImagesCard(props: {
  status: SeasonStatus;
  currentTime: number;
  duration: number;
  onSeek: (fraction: number) => void;
  sections?: SongSection[];
  bass?: BassBucket[];
}) {
  const s = props.status;
  const fraction = props.duration > 0 ? props.currentTime / props.duration : 0;
  // per-image visibility, remembered across sessions (localStorage)
  const [hidden, setHidden] = useState<Record<string, boolean>>(() => {
    try {
      const stored = localStorage.getItem("audio-images-hidden");
      return stored ? (JSON.parse(stored) as Record<string, boolean>) : {};
    } catch {
      return {};
    }
  });
  const toggle = (name: string) => {
    setHidden((prev) => {
      const next = { ...prev, [name]: !prev[name] };
      try {
        localStorage.setItem("audio-images-hidden", JSON.stringify(next));
      } catch {
        /* storage full/unavailable: visibility is best-effort */
      }
      return next;
    });
  };

  const seekFrom = (event: { clientX: number; currentTarget: HTMLElement }) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width > 0) props.onSeek((event.clientX - rect.left) / rect.width);
  };

  return (
    <Card class="flush">
      <div class="image-stack">
        {ANALYSIS_IMAGES.map((img) =>
          hidden[img.name] ? (
            <div key={img.name} class="image-hidden-row">
              <span class="muted">{img.label}</span>
              <button type="button" class="image-toggle ico-btn" onClick={() => toggle(img.name)}>
                <Icon glyph={Ico.eye} />
                show
              </button>
            </div>
          ) : (
            <div key={img.name} className="analysis-image analysis-row">
              <span class="stem-label">{img.label}</span>
              <div
                class="analysis-plot playhead-wrap seekable"
                role="slider"
                aria-label={`seek in ${img.label}`}
                aria-valuemin={0}
                aria-valuemax={Math.round(props.duration * 10) / 10}
                aria-valuenow={Math.round(props.currentTime * 10) / 10}
                onPointerDown={(event) => {
                  event.currentTarget.setPointerCapture(event.pointerId);
                  seekFrom(event);
                }}
                onPointerMove={(event) => {
                  if (event.buttons & 1) seekFrom(event);
                }}
              >
                <ArtifactImage account={s.account} season={s.season} path={`audio/analysis/${img.name}`} />
                {/* section markers from insights.json, drawn over the waveform:
                    one shaded band per section with a click-to-seek label chip */}
                {img.name === "wave.png" && props.duration > 0 && props.sections
                  ? props.sections.map((sec) => {
                      const left = Math.min(100, Math.max(0, (sec.start / props.duration) * 100));
                      const right = Math.min(100, Math.max(0, (sec.end / props.duration) * 100));
                      return (
                        <div
                          class="section-band"
                          aria-hidden="true"
                          style={{ left: `${left}%`, width: `${Math.max(0, right - left)}%` }}
                        >
                          <button
                            type="button"
                            class="section-chip"
                            title={`${sec.label} · ${fmtPrecise(sec.start)} – ${fmtPrecise(sec.end)}`}
                            onPointerDown={(event) => event.stopPropagation()}
                            onClick={() => props.onSeek(sec.start / props.duration)}
                          >
                            {sec.label}
                          </button>
                        </div>
                      );
                    })
                  : null}
                {/* bass pitch timeline as note ticks along the bottom edge of
                    the waveform; hover shows the bucket time range */}
                {img.name === "wave.png" && props.duration > 0 && props.bass
                  ? props.bass.map((bucket) => {
                      const left = Math.min(100, Math.max(0, (bucket.start / props.duration) * 100));
                      const right = Math.min(100, Math.max(0, (bucket.end / props.duration) * 100));
                      return (
                        <div
                          class="bass-tick"
                          style={{ left: `${left}%`, width: `${Math.max(0.4, right - left)}%` }}
                          title={`bass ${bucket.pitchClass} · ${fmtPrecise(bucket.start)} – ${fmtPrecise(bucket.end)}`}
                        >
                          <span>{bucket.pitchClass}</span>
                        </div>
                      );
                    })
                  : null}
                <button
                  type="button"
                  class="image-toggle ico-btn"
                  aria-label={`hide ${img.label}`}
                  title={`hide ${img.label}`}
                  onPointerDown={(event) => event.stopPropagation()}
                  onClick={() => toggle(img.name)}
                >
                  <Icon glyph={Ico.eyeOff} />
                  hide
                </button>
                {fraction > 0 ? <div class="playhead" style={{ left: `${fraction * 100}%` }} /> : null}
              </div>
            </div>
          ),
        )}
      </div>
    </Card>
  );
}

/** Embedded cover art of the song; hidden when there is none. */
function SongArtwork(props: { account: string; season: string }) {
  const [src, setSrc] = useState("");

  useEffect(() => {
    let objectUrl = "";
    let cancelled = false;
    setSrc("");
    api
      .fetchArtworkBlobUrl(props.account, props.season)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch(() => undefined); // 404: song carries no cover art
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [props.account, props.season]);

  if (!src) return null;
  return <img class="song-artwork" src={src} alt="album artwork" loading="lazy" />;
}

/** Computed (measured, not guessed) facts merged into insights.json. */
function MeasuredCard(props: { insights: Record<string, unknown> | null }) {
  const m = props.insights?.measured;
  if (!m || typeof m !== "object") return null;
  const measured = m as Record<string, unknown>;
  const obj = (key: string) => {
    const value = measured[key];
    return value !== null && typeof value === "object" ? (value as Record<string, unknown>) : null;
  };
  // measured numbers are floats with full precision; 2 decimals is plenty here
  const num = (value: unknown): string =>
    typeof value === "number" ? String(Math.round(value * 100) / 100) : strOr(value);
  const lufs = obj("momentary_lufs");
  const timeDomain = obj("time_domain");
  const spectral = obj("spectral");
  const phase = obj("phase_correlation");
  const onsets = obj("onsets");
  const musicData = obj("music");
  const musicKey =
    musicData && musicData.key !== null && typeof musicData.key === "object"
      ? (musicData.key as Record<string, unknown>)
      : null;
  const bass = musicData && Array.isArray(musicData.bass) ? (musicData.bass as Record<string, unknown>[]) : null;
  return (
    <Card title="measurements" icon={<Icon glyph={Ico.checkCircle} />}>
      <table class="kv">
        <tbody>
          {measured.duration_s !== undefined ? (
            <tr>
              <td>duration</td>
              <td class="mono">{stamp(measured.duration_s)}</td>
            </tr>
          ) : null}
          {lufs ? (
            <tr>
              <td>momentary loudness</td>
              <td class="mono">
                {strOr(lufs.min)}–{strOr(lufs.max)} LUFS (avg {strOr(lufs.avg)}, {strOr(
                  lufs.samples,
                )}{" "}
                samples)
              </td>
            </tr>
          ) : null}
          {timeDomain ? (
            <tr>
              <td>levels (RMS / peak / crest)</td>
              <td class="mono">
                {num(timeDomain.rms_level_db)} / {num(timeDomain.peak_level_db)} /{" "}
                {num(timeDomain.crest_factor_db)} dB
              </td>
            </tr>
          ) : null}
          {spectral ? (
            <tr>
              <td>spectral brightness (centroid)</td>
              <td class="mono">
                avg {num(spectral.centroid_avg)} Hz (max {num(spectral.centroid_max)})
              </td>
            </tr>
          ) : null}
          {spectral ? (
            <tr>
              <td>spectral change (flux)</td>
              <td class="mono">
                avg {num(spectral.flux_avg)} (max {num(spectral.flux_max)})
              </td>
            </tr>
          ) : null}
          {phase ? (
            <tr>
              <td>stereo correlation</td>
              <td class="mono">avg {num(phase.avg)}</td>
            </tr>
          ) : null}
          {onsets && Array.isArray(onsets.points) ? (
            <tr>
              <td>onsets</td>
              <td>
                {strOr(onsets.count)} detected ({strOr(onsets.per_minute)}/min)
                <details>
                  <summary class="muted">show points</summary>
                  <div class="mono">
                    {(onsets.points as unknown[])
                      .map((point) => stamp(point))
                      .join(", ")}
                  </div>
                </details>
              </td>
            </tr>
          ) : null}
          {musicKey ? (
            <tr>
              <td>measured key</td>
              <td class="mono">
                {strOr(musicKey.note)} {strOr(musicKey.scale)} (confidence {num(musicKey.salience)}
                {musicKey.runner_up
                  ? `, runner-up ${strOr(musicKey.runner_up)} ${num(musicKey.runner_up_salience)}`
                  : ""}
                )
              </td>
            </tr>
          ) : null}
          {bass && bass.length > 0 ? (
            <tr>
              <td>bass pitch timeline</td>
              <td>
                <table class="kv">
                  <tbody>
                    {bass.map((entry, i) => (
                      <tr key={i}>
                        <td class="mono">
                          {stamp(entry.start)}–{stamp(entry.end)}
                        </td>
                        <td class="mono">{strOr(entry.pitch_class)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </td>
            </tr>
          ) : null}
          {measured.tags && typeof measured.tags === "object" ? (
            <tr>
              <td>file tags</td>
              <td class="mono">
                {Object.entries(measured.tags as Record<string, unknown>)
                  .map(([k, v]) => `${k}=${String(v)}`)
                  .join(", ")}
              </td>
            </tr>
          ) : null}
        </tbody>
      </table>
    </Card>
  );
}

function strOr(value: unknown): string {
  return value === undefined || value === null ? "—" : String(value);
}

/** One aligned word; timestamps are [start, end] seconds in song time. */
type LyricWord = { start: number; end: number; text: string };

/** Group word timestamps into display lines: new line on a silence gap or
 * after sentence-ending punctuation followed by a short pause. */
function groupLyricLines(words: LyricWord[]): { start: number; words: LyricWord[] }[] {
  const lines: { start: number; words: LyricWord[] }[] = [];
  let current: LyricWord[] = [];
  words.forEach((word, i) => {
    if (current.length > 0) {
      const prev = words[i - 1] as LyricWord;
      const gap = word.start - prev.end;
      const sentenceEnd = /[.!?]["'’)\]]?$/.test(prev.text);
      if (gap > 0.7 || (sentenceEnd && gap > 0.3) || gap < -0.05) {
        lines.push({ start: current[0]?.start ?? 0, words: current });
        current = [];
      }
    }
    current.push(word);
  });
  if (current.length > 0) lines.push({ start: current[0]?.start ?? 0, words: current });
  return lines;
}

function parseWords(raw: unknown): LyricWord[] {
  if (!Array.isArray(raw)) return [];
  const out: LyricWord[] = [];
  for (const entry of raw) {
    if (
      Array.isArray(entry) &&
      entry.length >= 3 &&
      typeof entry[0] === "number" &&
      typeof entry[1] === "number" &&
      typeof entry[2] === "string"
    ) {
      out.push({ start: entry[0], end: entry[1], text: entry[2] });
    }
  }
  return out;
}

/** Display label for a stem waveform artifact path, e.g. "Vocals". */
function stemLabel(path: string): string {
  const name = path.slice("audio/asr/".length).replace(/-wave\.png$/, "");
  const kind = (name.split("-").pop() ?? "").toLowerCase();
  const label = kind.charAt(0).toUpperCase() + kind.slice(1);
  return label || name;
}

/** Stem waveforms + word-aligned lyrics timeline with synchronized playback. */
function AsrTab(props: { status: SeasonStatus }) {
  const s = props.status;
  const [config, setConfig] = useState<SeasonConfig | null>(null);
  const [stems, setStems] = useState<string[]>([]);
  const [lyrics, setLyrics] = useState<Record<string, unknown> | null>(null);
  const [aligned, setAligned] = useState(false);
  const [error, setError] = useState("");
  // master (song file) drives timing; stems are silent-sync slaves
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const stemRefs = useRef<Map<string, HTMLAudioElement>>(new Map());
  const [playing, setPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [src, setSrc] = useState("");
  const [stemSrc, setStemSrc] = useState<Record<string, string>>({});
  const [stemVolumes, setStemVolumes] = useState<Record<string, number>>({});
  // episode whose span the user last clicked on the timeline (highlights it)
  const [selectedEp, setSelectedEp] = useState("");

  const songStem = config?.song_file ? config.song_file.replace(/\.[^.]+$/, "") : "";

  useEffect(() => {
    let cancelled = false;
    api
      .getSeasonConfig(s.account, s.season)
      .then((config) => {
        if (!cancelled) setConfig(config);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    // stem waveforms = the *-wave.png artifacts the asr step renders
    api
      .listArtifacts(s.account, s.season)
      .then((files) => {
        if (cancelled) return;
        const order = ["vocals", "drums", "bass", "other"];
        const found = files
          .map((f) => f.path)
          .filter((p) => p.startsWith("audio/asr/") && p.endsWith("-wave.png"))
          .sort((a, b) => {
            const rank = (p: string) => {
              const name = p.slice("audio/asr/".length).replace(/-wave\.png$/, "");
              const idx = order.indexOf(name.split("-").pop() ?? "");
              return idx < 0 ? 99 : idx;
            };
            return rank(a) - rank(b) || a.localeCompare(b);
          });
        setStems(found);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [s.account, s.season]);

  // lyrics: aligned json preferred, plain lyrics as fallback
  useEffect(() => {
    if (!songStem) return;
    let cancelled = false;
    const load = async () => {
      try {
        const text = await api.artifactText(
          s.account,
          s.season,
          `audio/asr/${songStem}-lyrics-aligned.json`,
        );
        if (!cancelled) {
          setLyrics(JSON.parse(text) as Record<string, unknown>);
          setAligned(true);
        }
      } catch {
        try {
          const text = await api.artifactText(
            s.account,
            s.season,
            `audio/asr/${songStem}-lyrics.json`,
          );
          if (!cancelled) {
            setLyrics(JSON.parse(text) as Record<string, unknown>);
            setAligned(false);
          }
        } catch {
          /* no lyrics yet: not an error state for this tab */
        }
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [s.account, s.season, songStem]);

  // blob-fetch the song: the master clock (muted; stems carry the sound)
  useEffect(() => {
    setSrc("");
    if (!config?.song_file) return;
    let objectUrl = "";
    let cancelled = false;
    api
      .fetchArtifactBlobUrl(s.account, s.season, `audio/${config.song_file}`)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [config?.song_file, s.account, s.season]);

  // blob-fetch every stem audio next to its waveform artifact
  useEffect(() => {
    if (stems.length === 0) return;
    let cancelled = false;
    const urls: Record<string, string> = {};
    const created: string[] = [];
    void (async () => {
      await Promise.all(
        stems.map(async (path) => {
          // prefer the mp3 stem; fall back to a wav from an older run
          const stem = path.replace(/-wave\.png$/, ".mp3");
          const legacy = path.replace(/-wave\.png$/, ".wav");
          try {
            const url = await api.fetchArtifactBlobUrl(s.account, s.season, stem);
            if (cancelled) URL.revokeObjectURL(url);
            else {
              urls[path] = url;
              created.push(url);
            }
          } catch {
            try {
              const url = await api.fetchArtifactBlobUrl(s.account, s.season, legacy);
              if (!cancelled) {
                urls[path] = url;
                created.push(url);
              } else URL.revokeObjectURL(url);
            } catch {
              /* stem missing: that row simply stays silent */
            }
          }
        }),
      );
      if (cancelled) created.forEach((url) => URL.revokeObjectURL(url));
      else
        setStemSrc((prev) => {
          const keys = new Set(stems);
          const merged: Record<string, string> = { ...prev, ...urls };
          // drop (and revoke) URLs for stems no longer in the list — an asr
          // rerun replaces the stem set and the old blobs must not leak
          Object.entries(merged).forEach(([key, url]) => {
            if (!keys.has(key)) URL.revokeObjectURL(url);
          });
          return Object.fromEntries(Object.entries(merged).filter(([key]) => keys.has(key)));
        });
    })();
    return () => {
      cancelled = true;
    };
  }, [stems, s.account, s.season]);

  // set the same position on master + all stems so they never desync
  const seekAll = (seconds: number) => {
    const master = audioRef.current;
    if (!master) return;
    // duration is NaN before metadata loads; clamping by it would seek to 0
    const t = Number.isFinite(master.duration)
      ? Math.min(Math.max(0, seconds), master.duration)
      : Math.max(0, seconds);
    master.currentTime = t;
    stemRefs.current.forEach((el) => {
      el.currentTime = t;
    });
    setCurrentTime(t);
  };

  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    const tick = () => {
      const el = audioRef.current;
      if (el) {
        setCurrentTime(el.currentTime);
        // keep every stem glued to the master clock (correct drift > ~2 frames)
        stemRefs.current.forEach((slave) => {
          if (slave.paused) return;
          if (Math.abs(slave.currentTime - el.currentTime) > 0.07) {
            slave.currentTime = el.currentTime;
          }
        });
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing]);

  if (!s.asr_exists) {
    return (
      <Card title="asr" icon={<Icon glyph={Ico.microphone} />}>
        <p class="muted">no asr yet — run “asr” in the workspace tab.</p>
      </Card>
    );
  }

  const words = aligned && lyrics ? parseWords(lyrics.timestamps) : [];
  const lines = words.length > 0 ? groupLyricLines(words) : [];
  // the active word is the latest one whose start has passed
  let activeWord = -1;
  if (words.length > 0) {
    for (let i = 0; i < words.length; i++) {
      if ((words[i] as LyricWord).start <= currentTime + 0.02) activeWord = i;
    }
  }
  let wordIndex = 0;

  const togglePlay = () => {
    const el = audioRef.current;
    if (!el) return;
    if (el.paused) {
      // align the stems to the master before starting so playback stays in sync
      stemRefs.current.forEach((slave) => {
        slave.currentTime = el.currentTime;
      });
      // an autoplay-policy block or decode failure would otherwise surface as
      // an unhandled rejection with the UI stuck on the "play" state
      el.play().catch(() => setPlaying(false));
      stemRefs.current.forEach((slave) => void slave.play().catch(() => undefined));
    } else {
      el.pause();
      stemRefs.current.forEach((slave) => slave.pause());
    }
  };

  const setStemVolume = (path: string, value: number) => {
    setStemVolumes((prev) => ({ ...prev, [path]: value }));
    const el = stemRefs.current.get(path);
    if (el) el.volume = value;
  };

  /** an episode timeline segment: jump master + stems to the episode's start */
  const jumpToEpisode = (ep: SeasonStatus["episodes"][number]) => {
    setSelectedEp(ep.id);
    seekAll(ep.start);
  };

  /** transport volume: scales every stem (the master is muted), keeps per-stem
   * sliders in sync so nothing snaps when the user touches a single one. */
  const setMasterVolume = (value: number) => {
    setStemVolumes(Object.fromEntries(stems.map((path) => [path, value])));
    stemRefs.current.forEach((el) => {
      el.volume = value;
    });
  };

  /** The master slider reflects the whole mix, not whichever stem happens to
   *  sort first: binding it to stems[0] made the master snap to 0 when the
   *  first stem was muted and silently un-mute it when the master was dragged. */
  const masterVolume = stems.length
    ? Math.min(...stems.map((path) => stemVolumes[path] ?? 1))
    : 1;

  // seek by clicking/dragging anywhere on a stem image (x = track time)
  const stemFraction = duration > 0 ? currentTime / duration : 0;
  const stemSeekFrom = (event: { clientX: number; currentTarget: HTMLElement }) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width > 0) seekAll(((event.clientX - rect.left) / rect.width) * duration);
  };

  return (
    <>
      <Card title="stems" icon={<Icon glyph={Ico.note} />}>
        <EpisodeTimeline episodes={s.episodes} selected={selectedEp} onSelect={jumpToEpisode} />
        {src ? (
          <audio
            key={src}
            ref={audioRef}
            src={src}
            preload="metadata"
            muted
            style={{ display: "none" }}
            onPlay={() => setPlaying(true)}
            onPause={() => setPlaying(false)}
            onEnded={() => {
              setPlaying(false);
              stemRefs.current.forEach((slave) => slave.pause());
            }}
            onLoadedMetadata={(event) => setDuration(event.currentTarget.duration || 0)}
            onTimeUpdate={(event) => setCurrentTime(event.currentTarget.currentTime)}
          />
        ) : null}
        {stems.map((path) =>
          stemSrc[path] ? (
            <audio
              key={path}
              ref={(el) => {
                if (el) {
                  stemRefs.current.set(path, el);
                  el.volume = stemVolumes[path] ?? 1;
                } else {
                  stemRefs.current.delete(path);
                }
              }}
              src={stemSrc[path]}
              preload="metadata"
              style={{ display: "none" }}
            />
          ) : null,
        )}
        <SongTransport
          playing={playing}
          currentTime={currentTime}
          duration={duration}
          volume={masterVolume}
          onToggle={togglePlay}
          onVolume={setMasterVolume}
          hint="stems play synchronized — click or drag a stem image to move position"
        />
        {stems.length > 0 ? (
          <div class="stem-stack">
            {stems.map((path) => (
              <div class="stem-row" key={path}>
                <span class="stem-label">{stemLabel(path)}</span>
                <div
                  class="stem-image playhead-wrap seekable"
                  role="slider"
                  aria-label={`seek in ${stemLabel(path).toLowerCase()} stem`}
                  aria-valuemin={0}
                  aria-valuemax={Math.round(duration * 10) / 10}
                  aria-valuenow={Math.round(currentTime * 10) / 10}
                  onPointerDown={(event) => {
                    event.currentTarget.setPointerCapture(event.pointerId);
                    stemSeekFrom(event);
                  }}
                  onPointerMove={(event) => {
                    if (event.buttons & 1) stemSeekFrom(event);
                  }}
                >
                  <ArtifactImage account={s.account} season={s.season} path={path} />
                  {stemFraction > 0 ? (
                    <div class="playhead" style={{ left: `${stemFraction * 100}%` }} />
                  ) : null}
                </div>
                <input
                  type="range"
                  class="stem-volume"
                  aria-label={`${stemLabel(path)} volume`}
                  min={0}
                  max={1}
                  step={0.01}
                  value={stemVolumes[path] ?? 1}
                  onInput={(event) => setStemVolume(path, Number(event.currentTarget.value))}
                />
              </div>
            ))}
          </div>
        ) : (
          <p class="muted">no stem waveforms — rerun “asr” to render them.</p>
        )}
        <ErrorText error={error} />
      </Card>
      <Card title="lyrics" icon={<Icon glyph={Ico.text} />}>
        {lines.length > 0 ? (
          <div class="lyrics-timeline">
            {lines.map((line, li) => (
              <div class="lyrics-line" key={li}>
                <button
                  type="button"
                  class="lyrics-stamp mono"
                  title="play from this line"
                  onClick={() => {
                    seekAll(line.start);
                    // play-if-paused: togglePlay() would PAUSE an already-playing deck
                    if (audioRef.current?.paused) togglePlay();
                  }}
                >
                  <Icon glyph={Ico.play} /> {fmtPrecise(line.start)}
                </button>
                <span class="lyrics-words">
                  {line.words.map(() => {
                    const word = words[wordIndex++];
                    const idx = wordIndex - 1;
                    return (
                      <button
                        type="button"
                        key={idx}
                        class={idx === activeWord ? "lyric-word active" : "lyric-word"}
                        title={`${fmtPrecise(word.start)} – ${fmtPrecise(word.end)}`}
                        onClick={() => {
                          seekAll(word.start);
                          if (audioRef.current?.paused) togglePlay();
                        }}
                      >
                        {word.text}
                      </button>
                    );
                  })}
                </span>
              </div>
            ))}
          </div>
        ) : lyrics && typeof lyrics.lyrics === "string" ? (
          <p class="muted">no timestamps — plain text only.</p>
        ) : (
          <p class="muted">no lyrics yet — run “asr” in the workspace tab.</p>
        )}
      </Card>
    </>
  );
}

function ImageTab(props: { status: SeasonStatus }) {
  const s = props.status;
  const [selected, setSelected] = useState("");
  // default to the first image once the list arrives, so details show without a click
  const active = selected || s.images[0]?.name || "";

  return (
    <>
      <Card title="images" icon={<Icon glyph={Ico.image} />}>
        {s.images.length === 0 ? (
          <p class="muted">
            no images yet — upload a character image and run “image” in the workspace tab.
          </p>
        ) : (
          <div class="grid">
            {s.images.map((img) => (
              <button
                key={img.name}
                class={img.name === active ? "pressed" : ""}
                onClick={() => setSelected(img.name)}
                title={img.name}
              >
                <ArtifactImage account={s.account} season={s.season} path={`image/${img.name}`} />
                <div class="muted">
                  <Icon glyph={iconForPath(img.name)} /> {img.name}
                </div>
              </button>
            ))}
          </div>
        )}
      </Card>
      <ImageDetails status={s} selected={active} />
    </>
  );
}

/** Icon matching a season artifact's kind; used for file-list captions. */
function iconForPath(path: string): string {
  const p = path.toLowerCase();
  if (/\.(mp3|wav|ogg|m4a|flac)$/.test(p)) return Ico.music;
  if (/\.(mp4|mov|webm|mkv)$/.test(p)) return Ico.film;
  if (/\.(png|jpe?g|webp)$/.test(p)) return Ico.image;
  return Ico.file;
}

/** Full analysis details for the selected season image (character/style JSON). */
function ImageDetails(props: { status: SeasonStatus; selected: string }) {
  const s = props.status;
  const [json, setJson] = useState<Record<string, unknown> | null>(null);
  const [raw, setRaw] = useState("");
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);

  const isChar = props.selected.startsWith("char-");
  const isStyle = props.selected.startsWith("style-");
  const analysisPath =
    props.selected && (isChar || isStyle)
      ? `image/analysis/${isChar ? "character" : "style"}.json`
      : "";

  useEffect(() => {
    setJson(null);
    setRaw("");
    setError("");
    setLoaded(false);
    if (!analysisPath) return;
    api
      .artifactText(s.account, s.season, analysisPath)
      .then((text) => {
        try {
          setJson(JSON.parse(text) as Record<string, unknown>);
        } catch {
          setRaw(text);
        }
        setLoaded(true);
      })
      .catch((err: Error) => {
        setError(`no ${isChar ? "character" : "style"} analysis yet — run “image” first: ${err.message}`);
        setLoaded(true);
      });
  }, [analysisPath, s.account, s.season, isChar, isStyle]);

  if (!props.selected) {
    return (
      <Card title="details" icon={<Icon glyph={Ico.magnify} />}>
        <p class="muted">select an image to see its analysis details.</p>
      </Card>
    );
  }
  const img = s.images.find((candidate) => candidate.name === props.selected);
  return (
    <Card title="details" icon={<Icon glyph={Ico.magnify} />}>
      <table class="kv">
        <tbody>
          <tr>
            <td>file</td>
            <td class="mono">{props.selected}</td>
          </tr>
          <tr>
            <td>kind</td>
            <td>{isChar ? "character" : isStyle ? "style reference" : "other image"}</td>
          </tr>
          <tr>
            <td>size</td>
            <td class="mono">{img ? `${(img.size / 1024).toFixed(0)} KB` : "—"}</td>
          </tr>
          <tr>
            <td>analysis</td>
            <td>
              {isChar || isStyle ? (
                <Badge
                  state={loaded ? (json || raw ? "done" : "failed") : "pending"}
                />
              ) : (
                <Badge state="none" />
              )}
            </td>
          </tr>
        </tbody>
      </table>
      <ErrorText error={error} />
      {json ? <AnalysisDetails json={json} /> : null}
      {raw && !json ? (
        <>
          <h3 style={{ marginTop: "14px" }}>{analysisPath}</h3>
          <div class="textpanel mono">{raw}</div>
        </>
      ) : null}
    </Card>
  );
}

/** Render a character/style analysis JSON as labelled sections. */
function AnalysisDetails(props: { json: Record<string, unknown> }) {
  const LABELS: Record<string, string> = {
    name: "name",
    description: "description",
    appearance: "appearance",
    palette: "palette",
    outfit: "outfit",
    "camera-language": "camera language",
    "character-description": "short character description (provider prompt)",
  };
  const entries = Object.entries(props.json);
  return (
    <>
      <h3 style={{ marginTop: "14px" }}>analysis</h3>
      <table class="kv">
        <tbody>
          {entries.map(([key, value]) => (
            <tr key={key}>
              <td>{LABELS[key] ?? key}</td>
              <td>
                {Array.isArray(value) ? (
                  <ul class="mono" style={{ margin: 0, paddingLeft: "18px" }}>
                    {value.map((v, i) => (
                      <li key={i}>{String(v)}</li>
                    ))}
                  </ul>
                ) : (
                  <span style={{ whiteSpace: "pre-wrap" }}>{String(value ?? "")}</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

/** Playback sizing for the inline video player. */
type VideoFit = "actual" | "full" | "viewport" | "half";

/** Human-readable bitrate from an ffprobe bit_rate string ("3145728" -> "3.1 Mb/s"). */
function formatBitrate(bitRate: string | undefined): string {
  const bps = Number(bitRate);
  if (!Number.isFinite(bps) || bps <= 0) return "—";
  return bps >= 1_000_000
    ? `${(bps / 1_000_000).toFixed(1)} Mb/s`
    : `${Math.round(bps / 1000)} kb/s`;
}

/**
 * Colored, collapsible JSON viewer for captured wire payloads. Nodes deeper
 * than four levels start collapsed; unparseable text falls back to plain.
 */
function JsonPanel(props: { text: string }) {
  let parsed: object | unknown[];
  try {
    parsed = JSON.parse(props.text) as object | unknown[];
  } catch {
    return <div class="textpanel mono">{props.text}</div>;
  }
  return (
    <div class="json-panel">
      <JsonView data={parsed} style={defaultStyles} shouldExpandNode={(level) => level < 4} />
    </div>
  );
}

/** Prompt files carry a `key: value` metadata header before the
 * `-----8<-----` separator; split it off the body for display. */
function splitPromptFile(text: string): { header: Array<[string, string]>; body: string } {
  const marker = text.match(/^-----8<-----\n?/m);
  if (!marker || marker.index === undefined) return { header: [], body: text };
  const head = text.slice(0, marker.index);
  const body = text.slice(marker.index + marker[0].length);
  const header: Array<[string, string]> = [];
  for (const line of head.split("\n")) {
    const m = line.match(/^([A-Za-z_][\w-]*):\s?(.*)$/);
    if (m) header.push([m[1], m[2]]);
    else if (line.trim()) header.push(["", line]);
  }
  return { header, body };
}

/** Read-only metadata block shown above the prompt body. */
function PromptHeader(props: { text: string; file?: string }) {
  const { header } = splitPromptFile(props.text);
  if (!header.length && !props.file) return null;
  return (
    <table class="prompt-meta">
      <tbody>
        {props.file ? (
          <tr>
            <td>file</td>
            <td class="mono">project/{props.file}</td>
          </tr>
        ) : null}
        {header.map(([k, v], i) =>
          k ? (
            <tr key={i}>
              <td>{k}</td>
              <td class="mono">{v}</td>
            </tr>
          ) : (
            <tr key={i}>
              <td colSpan={2}>{v}</td>
            </tr>
          )
        )}
      </tbody>
    </table>
  );
}

/** Prompt text without the metadata header (empty body -> whole text). */
function promptBody(text: string): string {
  return splitPromptFile(text).body;
}

/** One timecoded prompt cut: `[start-end]` seconds plus its text. */
export type PromptCut = { start: number; end: number; text: string };

/** A prompt cut always starts a line with its `[start-end]` timecode; real
 * prompt files stack cuts back-to-back with no blank line between them. */
const PROMPT_CUT_LINE = /^\[(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)\]\s?/;

/** Parse a prompt body line-wise: every `[start-end]` line opens a cut
 * (following non-blank lines extend it); other prose becomes head (before
 * the first cut) or notes (after, e.g. the lyric-cue appendix), grouped
 * into blank-line-separated paragraphs. Returns null when the body carries
 * no timecode markers at all, so the caller falls back to the plain
 * paragraph render. */
export function parsePromptSegments(body: string): { head: string[]; cuts: PromptCut[]; notes: string[] } | null {
  if (!/\[\d+(?:\.\d+)?-\d+(?:\.\d+)?\]/.test(body)) return null;
  const head: string[] = [];
  const cuts: PromptCut[] = [];
  const notes: string[] = [];
  let seenCut = false;
  let current: PromptCut | null = null;
  let openPara: string[] = [];
  const flushPara = () => {
    if (!openPara.length) return;
    (seenCut ? notes : head).push(openPara.join("\n"));
    openPara = [];
  };
  for (const raw of body.split("\n")) {
    const line = raw.trimEnd();
    const m = line.match(PROMPT_CUT_LINE);
    if (m) {
      flushPara();
      seenCut = true;
      current = { start: Number(m[1]), end: Number(m[2]), text: line.slice(m[0].length) };
      cuts.push(current);
      continue;
    }
    if (!line.trim()) {
      current = null;
      flushPara();
      continue;
    }
    if (current) current.text += `\n${line}`;
    else openPara.push(line);
  }
  flushPara();
  return { head, cuts, notes };
}

/** Clip-relative seconds as `m:ss.cc` (e.g. 137.69 -> "2:17.69"). */
export function formatTimecode(seconds: number): string {
  const total = Math.max(0, Math.round(seconds * 100));
  const minutes = Math.floor(total / 6000);
  const secs = Math.floor((total % 6000) / 100);
  const cs = total % 100;
  return `${minutes}:${String(secs).padStart(2, "0")}.${String(cs).padStart(2, "0")}`;
}

/** Prompt body shown as a timeline plus one block per timecoded cut.
 * Paragraphs without timecodes stay above (head) or below (notes) the
 * cuts; bodies without any timecode fall back to the plain render. */
function PromptSegments(props: { body: string }) {
  const parsed = parsePromptSegments(props.body);
  // index of the cut block flashed after a timeline-segment click (-1: none)
  const [flash, setFlash] = useState(-1);
  const flashTimerRef = useRef(0);
  // one timer at a time, and none left firing into an unmounted view
  useEffect(
    () => () => window.clearTimeout(flashTimerRef.current),
    []
  );
  if (!parsed) {
    return (
      <div class="textpanel mono prompt-body">
        {props.body
          .split("\n")
          .map((line, i) =>
            line.trim() ? (
              <p class="prompt-cut" key={i}>
                {line}
              </p>
            ) : (
              // blank separator lines: add vertical space only
              <span class="prompt-gap" key={i}>
                {"\n"}
              </span>
            )
          )}
      </div>
    );
  }
  const { head, cuts, notes } = parsed;
  const total = cuts.reduce((max, cut) => Math.max(max, cut.end), 0);
  const pct = (value: number) => (total > 0 ? (value / total) * 100 : 0);
  /** timeline segment click: glide to the cut block and flash it once */
  const jump = (i: number) => {
    document.getElementById(`prompt-cut-${i}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    setFlash(i);
    window.clearTimeout(flashTimerRef.current);
    flashTimerRef.current = window.setTimeout(() => setFlash(-1), 1300);
  };
  return (
    <>
      {head.map((para, i) => (
        <p class="prompt-note" key={`h${i}`}>
          {para}
        </p>
      ))}
      <div class="prompt-timeline">
        {cuts.map((cut, i) => (
          <div
            key={i}
            class="prompt-timeline-seg"
            role="button"
            tabIndex={0}
            aria-label={`cut ${String(i + 1)}: ${formatTimecode(cut.start)} to ${formatTimecode(cut.end)}`}
            style={{
              left: `${pct(cut.start)}%`,
              width: `${Math.max(pct(cut.end) - pct(cut.start), 0.5)}%`,
              animationDelay: `${i * 70}ms`,
            }}
            title={`#${i + 1}  ${formatTimecode(cut.start)} - ${formatTimecode(cut.end)}  (${(cut.end - cut.start).toFixed(2)}s)`}
            onClick={() => jump(i)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                jump(i);
              }
            }}
          />
        ))}
      </div>
      <div class="prompt-timeline-scale" aria-hidden="true">
        <span>0:00.00</span>
        <span>{formatTimecode(total)}</span>
      </div>
      {cuts.map((cut, i) => (
        <div class={`prompt-cut-block${flash === i ? " flash" : ""}`} id={`prompt-cut-${i}`} key={i}>
          <div class="prompt-cut-time mono">
            <span class="prompt-cut-index">{i + 1}</span>
            {formatTimecode(cut.start)} - {formatTimecode(cut.end)}
            <span class="prompt-cut-duration">{(cut.end - cut.start).toFixed(2)}s</span>
          </div>
          <div class="prompt-cut-text mono">{cut.text}</div>
        </div>
      ))}
      {notes.map((para, i) => (
        <p class="prompt-note mono" key={`n${i}`}>
          {para}
        </p>
      ))}
    </>
  );
}

/** The six per-episode tweak range keys (guides workflow). */
type RangeKey =
  | "text_share_min"
  | "text_share_max"
  | "cuts_min"
  | "cuts_max"
  | "character_min"
  | "character_max";

type SeasonDoc = { synopsis?: string; visual_direction?: string; motifs?: string[] };
type EpisodeDoc = {
  summary?: string;
  beats?: string[];
  tweaks?: { text_share?: number; cuts?: number; character_pct?: number };
};

function parseJsonSafe<T>(raw: string): T | null {
  try {
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

/** Pretty-printed JSON view with a plain-text fallback. */
function CaptureJson(props: { text: string }) {
  // validate before rendering: JSONView only takes parsed objects; the
  // react-hooks error-boundaries rule forbids JSX inside try/catch
  let parsed: object | unknown[] | undefined;
  try {
    parsed = JSON.parse(props.text) as object | unknown[];
  } catch {
    // keep parsed undefined: fall through to the plain-text view
  }
  return parsed === undefined ? (
    <div class="textpanel mono">{props.text}</div>
  ) : (
    <JsonPanel text={props.text} />
  );
}

/** Episode picker table shared by the guides and prompts tabs: clicking a
 *  row toggles the selection and loads that episode's artifacts. */
/** Episode-position timeline shown above the episode tables: every episode
 *  is a clickable gradient segment spanning its song-seconds slice of the
 *  season; clicking (or Enter/Space) selects the row below it, and the
 *  selected episode keeps a highlighted ring. */
function EpisodeTimeline(props: {
  episodes: SeasonStatus["episodes"];
  selected: string;
  onSelect: (ep: SeasonStatus["episodes"][number]) => void;
}) {
  const total = props.episodes.reduce((max, ep) => Math.max(max, ep.end), 0);
  if (!(total > 0)) return null;
  const pct = (value: number) => (value / total) * 100;
  return (
    <>
      <div class="prompt-timeline">
        {props.episodes.map((ep) => (
          <div
            key={ep.id}
            class={`prompt-timeline-seg${ep.id === props.selected ? " active" : ""}`}
            role="button"
            tabIndex={0}
            aria-label={`${ep.id}: ${stamp(ep.start)} to ${stamp(ep.end)}`}
            style={{ left: `${pct(ep.start)}%`, width: `${Math.max(pct(ep.end - ep.start), 0.5)}%` }}
            title={`${ep.id}  ${stamp(ep.start)} - ${stamp(ep.end)}  (${(ep.end - ep.start).toFixed(1)}s)`}
            onClick={() => props.onSelect(ep)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                props.onSelect(ep);
              }
            }}
          />
        ))}
      </div>
      <div class="prompt-timeline-scale" aria-hidden="true">
        <span>0:00.0</span>
        <span>{stamp(total)}</span>
      </div>
    </>
  );
}

function EpisodeTable(props: {
  episodes: SeasonStatus["episodes"];
  selected: string;
  onSelect: (ep: SeasonStatus["episodes"][number]) => void;
  markers?: Array<"prompt" | "caption">;
  renderActions?: (ep: SeasonStatus["episodes"][number]) => ComponentChildren;
}) {
  return (
    <Card title="episodes" icon={<Icon glyph={Ico.film} />}>
      {props.episodes.length === 0 ? (
        <p class="muted">no analysis yet — run “audio” in the workspace tab.</p>
      ) : (
        <>
          <EpisodeTimeline episodes={props.episodes} selected={props.selected} onSelect={props.onSelect} />
          <table class="video-table">
          <thead>
            <tr>
              <th>episode</th>
              <th>from</th>
              <th>to</th>
              <th>len</th>
              {props.markers?.map((m) => (
                <th key={m}>{m}</th>
              ))}
              {props.renderActions ? <th>actions</th> : null}
            </tr>
          </thead>
          <tbody>
            {props.episodes.map((ep) => (
              <tr
                key={ep.id}
                class={ep.id === props.selected ? "active" : ""}
                tabIndex={0}
                role="button"
                aria-pressed={ep.id === props.selected}
                onClick={() => props.onSelect(ep)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    props.onSelect(ep);
                  }
                }}
              >
                <td>{ep.id}</td>
                <td class="mono">{stamp(ep.start)}</td>
                <td class="mono">{stamp(ep.end)}</td>
                <td class="mono">{(ep.end - ep.start).toFixed(1)}s</td>
                {props.markers?.includes("prompt") ? <td>{ep.prompt_exists ? "✓" : "—"}</td> : null}
                {props.markers?.includes("caption") ? <td>{ep.caption_exists ? "✓" : "—"}</td> : null}
                {props.renderActions ? (
                  <td class="row-actions">{props.renderActions(ep)}</td>
                ) : null}
              </tr>
            ))}
          </tbody>
          </table>
        </>
      )}
    </Card>
  );
}

/**
 * Guides authoring surface for a season: the tweak ranges (regenerate-guides
 * re-rolls and regenerates), the season series bible and the per-episode
 * guideline of the selected episode - both hand-editable before prompts run -
 * plus the guideline LLM request capture.
 */
function GuidesTab(props: {
  status: SeasonStatus;
  reload: () => void;
  liveRun: RunStatus | null;
  setLiveRun: (r: RunStatus | null) => void;
}) {
  const s = props.status;
  // a guides run outlives this tab's mount (switching tabs resets the local
  // busy state); the module-scope live run is what actually blocks a second one
  const runBusy = Boolean(props.liveRun && !isTerminal(props.liveRun));
  const [selected, setSelected] = useState<string>("");
  const [cfg, setCfg] = useState<SeasonConfig | null>(null);
  const [summaryRaw, setSummaryRaw] = useState("");
  const [episodeSummaryRaw, setEpisodeSummaryRaw] = useState("");
  const [captureRaw, setCaptureRaw] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<"" | "bible" | "episode">("");
  const [draft, setDraft] = useState("");
  const [lastSaved, setLastSaved] = useState<SeasonConfig | null>(null);
  const [saveNote, setSaveNote] = useState("");
  const loadSeqRef = useRef(0);

  const loadSummary = useCallback(() => {
    api
      .artifactText(s.account, s.season, `prompt/${s.season}-summary.json`)
      .then(setSummaryRaw)
      .catch(() => setSummaryRaw("(no season guide yet - run guides)"));
  }, [s.account, s.season]);

  useEffect(() => {
    api
      .getSeasonConfig(s.account, s.season)
      .then((loaded) => {
        setCfg(loaded);
        setLastSaved({ ...loaded });
      })
      .catch(() => setCfg(null));
    loadSummary();
  }, [s.account, s.season, loadSummary]);

  const load = useCallback(
    (episode: string) => {
      const seq = ++loadSeqRef.current; // drops late responses when switching fast
      setEpisodeSummaryRaw("");
      setCaptureRaw("");
      setEditing("");
      setDraft("");
      setError("");
      if (!episode) return;
      api
        .artifactText(s.account, s.season, `prompt/${s.season}-${episode}-summary.json`)
        .then((t) => {
          if (loadSeqRef.current === seq) setEpisodeSummaryRaw(t);
        })
        .catch(() => {
          if (loadSeqRef.current === seq)
            setEpisodeSummaryRaw("(no per-episode guideline yet - run guides)");
        });
      // the real LLM payload lives as an llm-request-*.json capture in
      // prompt/; identify this episode's summary call by marker phrase
      (async () => {
        try {
          const files = await api.listArtifacts(s.account, s.season);
          const caps = files
            .filter((f) => f.path.startsWith("prompt/llm-request-"))
            .sort((a, b) => (a.path < b.path ? 1 : -1)); // newest first
          for (const f of caps) {
            const text = await api.artifactText(s.account, s.season, f.path);
            if (text.includes(`Episode ${episode} covers`)) {
              if (loadSeqRef.current === seq) setCaptureRaw(text);
              return;
            }
          }
          if (loadSeqRef.current === seq) setCaptureRaw("");
        } catch {
          if (loadSeqRef.current === seq) setCaptureRaw("");
        }
      })();
    },
    [s.account, s.season]
  );

  function selectRow(ep: SeasonStatus["episodes"][number]) {
    setSelected(ep.id === selected ? "" : ep.id);
    load(ep.id === selected ? "" : ep.id);
  }

  /** The three min/max tweak pairs; dragging one end past the other pushes
   *  the pair along instead of leaving an invalid (min > max) state that
   *  would 400 the whole config save with an unnamed field. */
  const RANGE_PAIRS: [RangeKey, RangeKey][] = [
    ["text_share_min", "text_share_max"],
    ["cuts_min", "cuts_max"],
    ["character_min", "character_max"],
  ];

  function setRange(key: RangeKey, value: number) {
    setCfg((prev) => {
      if (!prev) return prev;
      const next: SeasonConfig = { ...prev, [key]: value };
      for (const [lo, hi] of RANGE_PAIRS) {
        if (next[lo] > next[hi]) {
          if (key === lo) next[hi] = next[lo];
          else next[lo] = next[hi];
        }
      }
      return next;
    });
  }

  function setConfigField<K extends keyof SeasonConfig>(key: K, value: SeasonConfig[K]) {
    setCfg((prev) => (prev ? { ...prev, [key]: value } : prev));
  }

  /** Only the keys this tab edits: a full-object PUT would clobber newer
   *  server-side values (init re-tile, other editors) with this stale
   *  snapshot. */
  function guidesKeys(source: SeasonConfig) {
    return {
      prompt_hints: source.prompt_hints,
      system_instructions: source.system_instructions,
      prompt_instructions: source.prompt_instructions,
      story_tone: source.story_tone,
      sound_direction: source.sound_direction,
      arc_style: source.arc_style,
      text_share_min: source.text_share_min,
      text_share_max: source.text_share_max,
      cuts_min: source.cuts_min,
      cuts_max: source.cuts_max,
      character_min: source.character_min,
      character_max: source.character_max,
    };
  }

  /** Did anything this tab saves change since *saved*? Comparing only the
   *  three text fields used to miss the story tone/direction/arc fields and
   *  the tweak ranges, which feed the prompts LLM just the same. */
  function guidesChanged(saved: SeasonConfig, current: SeasonConfig) {
    const before = guidesKeys(saved) as Record<string, unknown>;
    const after = guidesKeys(current) as Record<string, unknown>;
    return Object.keys(before).some((key) => before[key] !== after[key]);
  }

  /** The prompt-steering text fields do not affect the guides themselves, so
   *  saving them must not re-run the guides LLM. */
  async function saveTextInputs() {
    if (!cfg) return;
    setBusy("text");
    setError("");
    setSaveNote("");
    try {
      const res = await api.putSeasonConfig(s.account, s.season, guidesKeys(cfg));
      setSaveNote(res.message);
      setLastSaved({ ...cfg });
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  /** Save the edited ranges, then re-run guides with force so the new
   *  ranges are sampled into fresh baked values. */
  async function regenerateGuides() {
    setBusy("guides");
    setError("");
    try {
      if (cfg) await api.putSeasonConfig(s.account, s.season, guidesKeys(cfg));
      const run0 = await api.startRun(s.account, s.season, { workflow: "guides", force: true });
      props.setLiveRun(run0);
      const final = await pollRun(run0.id, undefined, 1500);
      // a failed run must surface here too: silently clearing "busy" would
      // look like success and hide the LLM error
      if (final.status !== "succeeded") throw new Error(final.error || `guides run ${final.status}`);
      loadSummary();
      load(selected);
      if (cfg) setLastSaved({ ...cfg });
      props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  function startEdit(kind: "bible" | "episode") {
    setEditing(kind);
    setDraft(kind === "bible" ? summaryRaw : episodeSummaryRaw);
    setError("");
  }

  async function saveEdit() {
    setBusy("save");
    setError("");
    try {
      if (editing === "bible") {
        await api.putSeasonGuide(s.account, s.season, draft);
        setSummaryRaw(draft);
      } else if (editing === "episode" && selected) {
        await api.putEpisodeGuide(s.account, s.season, selected, draft);
        setEpisodeSummaryRaw(draft);
      }
      setEditing("");
      props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  const summaryDoc = parseJsonSafe<SeasonDoc>(summaryRaw);
  const episodeDoc = parseJsonSafe<EpisodeDoc>(episodeSummaryRaw);

  return (
    <>
      <Card title="guides" icon={<Icon glyph={Ico.book} />}>
        {!s.guides_exist ? (
          <p class="muted">no guides yet — run “guides” in the workspace tab.</p>
        ) : null}
        {cfg ? (
          <>
            <div class="field-row">
              <TextField
                label="prompt hints"
                value={cfg.prompt_hints}
                onInput={(v) => setConfigField("prompt_hints", v)}
                placeholder="season story/plot hints (optional)"
              />
            </div>
            <TextArea
              label="system instructions (prompts workflow)"
              value={cfg.system_instructions}
              onInput={(v) => setConfigField("system_instructions", v)}
              placeholder="appended to every prompts-workflow system prompt (optional)"
            />
            <TextArea
              label="prompt instructions (prompts workflow)"
              value={cfg.prompt_instructions}
              onInput={(v) => setConfigField("prompt_instructions", v)}
              placeholder="appended to every prompts-workflow user prompt (optional)"
            />
            {s.mode === "story" ? (
              <>
                <TextArea
                  label="story tone"
                  value={cfg.story_tone}
                  onInput={(v) => setConfigField("story_tone", v)}
                  placeholder="dark sci-fi with a hopeful undertone"
                />
                <TextArea
                  label="sound direction"
                  value={cfg.sound_direction}
                  onInput={(v) => setConfigField("sound_direction", v)}
                  placeholder="ambient synth score, no vocals"
                />
                <div class="field">
                  <label>arc style</label>
                  <select
                    aria-label="arc style"
                    value={cfg.arc_style}
                    onChange={(e) => setConfigField("arc_style", e.currentTarget.value)}
                  >
                    <option value="episodic">episodic</option>
                    <option value="serialized">serialized</option>
                  </select>
                  <p class="hint">
                    episodic: each episode self-contained · serialized: one arc resumed across episodes
                  </p>
                </div>
              </>
            ) : null}
          </>
        ) : null}
        {cfg
          ? [
              s.mode === "story" ? null : (
                <div class="tweak-row" key="ts">
                  <b>text frequency</b>
                  <RangeField
                    label="min"
                    min={0}
                    max={100}
                    value={String(cfg.text_share_min)}
                    title="lower bound of the per-episode on-screen-text budget"
                    onInput={(v) => setRange("text_share_min", Number(v))}
                  />
                  <RangeField
                    label="max"
                    min={0}
                    max={100}
                    value={String(cfg.text_share_max)}
                    title="upper bound of the per-episode on-screen-text budget"
                    onInput={(v) => setRange("text_share_max", Number(v))}
                  />
                </div>
              ),
              <div class="tweak-row" key="cuts">
                <b>camera cuts</b>
                <RangeField
                  label="min"
                  min={0}
                  max={10}
                  value={String(cfg.cuts_min)}
                  title="lower bound of camera cuts per episode"
                  onInput={(v) => setRange("cuts_min", Number(v))}
                />
                <RangeField
                  label="max"
                  min={0}
                  max={10}
                  value={String(cfg.cuts_max)}
                  title="upper bound of camera cuts per episode"
                  onInput={(v) => setRange("cuts_max", Number(v))}
                />
              </div>,
              <div class="tweak-row" key="char">
                <b>character presence</b>
                <RangeField
                  label="min"
                  min={0}
                  max={100}
                  value={String(cfg.character_min)}
                  title="lower bound of the percent of sequences featuring the character"
                  onInput={(v) => setRange("character_min", Number(v))}
                />
                <RangeField
                  label="max"
                  min={0}
                  max={100}
                  value={String(cfg.character_max)}
                  title="upper bound of the percent of sequences featuring the character"
                  onInput={(v) => setRange("character_max", Number(v))}
                />
              </div>,
            ]
          : null}
        {cfg && lastSaved !== null && guidesChanged(lastSaved, cfg) ? (
          <p class="muted">
            hints/instructions changed since last save - regenerate prompts and
            captions so they use the new text.
          </p>
        ) : null}
        <div class="row" style={{ marginTop: "10px" }}>
          <button
            class="accent ico-btn"
            type="button"
            disabled={Boolean(busy) || !cfg}
            onClick={saveTextInputs}
            title="save the hints and instructions above"
          >
            <Icon glyph={Ico.check} />
            {busy === "text" ? "saving…" : "save text inputs"}
          </button>
          <button
            class="ico-btn"
            disabled={Boolean(busy) || runBusy || !cfg || !s.analysis_exists}
            onClick={regenerateGuides}
            title="save the ranges and text inputs above and regenerate every guide"
          >
            <Icon glyph={Ico.refresh} />
            {busy === "guides" ? "regenerating…" : "regenerate guides"}
          </button>
        </div>
        {saveNote ? <p class="muted">{saveNote}</p> : null}
      </Card>
      <Card title="season series bible" icon={<Icon glyph={Ico.book} />}>
        <div class="row" style={{ margin: "0 0 10px" }}>
          {editing === "bible" ? (
            <>
              {draft !== summaryRaw ? <span class="muted">• unsaved changes</span> : null}
              <button class="accent ico-btn" disabled={Boolean(busy)} onClick={saveEdit}>
                <Icon glyph={Ico.check} />
                {busy === "save" ? "saving…" : "save"}
              </button>
              <button
                class="ico-btn"
                onClick={() => startEdit("bible")}
                title="reset to saved json"
              >
                <Icon glyph={Ico.undo} />
                reset
              </button>
              <button class="ico-btn" onClick={() => setEditing("")}>
                <Icon glyph={Ico.close} />
                cancel
              </button>
            </>
          ) : (
            <button class="ico-btn" disabled={!summaryDoc} onClick={() => startEdit("bible")}>
              <Icon glyph={Ico.pencil} />
              edit
            </button>
          )}
        </div>
        {editing === "bible" ? (
          <textarea
            class="mono"
            rows={12}
            value={draft}
            onInput={(e) => setDraft((e.target as HTMLTextAreaElement).value)}
          />
        ) : summaryDoc ? (
          <>
            <h5>synopsis</h5>
            <p>{summaryDoc.synopsis ?? ""}</p>
            {summaryDoc.visual_direction ? (
              <>
                <h5>visual direction</h5>
                <p>{summaryDoc.visual_direction}</p>
              </>
            ) : null}
            {summaryDoc.motifs?.length ? (
              <>
                <h5>motifs</h5>
                <ul>
                  {summaryDoc.motifs.map((m) => (
                    <li key={m}>{m}</li>
                  ))}
                </ul>
              </>
            ) : null}
          </>
        ) : (
          <div class="textpanel mono">
            {summaryRaw || "loading season guide…"}
          </div>
        )}
      </Card>
      <EpisodeTable episodes={s.episodes} selected={selected} onSelect={selectRow} />
      {selected ? (
        <Card title="episode guidelines" icon={<Icon glyph={Ico.book} />}>
          <div class="row" style={{ margin: "0 0 10px" }}>
            {editing === "episode" ? (
              <>
                {draft !== episodeSummaryRaw ? (
                  <span class="muted">• unsaved changes</span>
                ) : null}
                <button class="accent ico-btn" disabled={Boolean(busy)} onClick={saveEdit}>
                  <Icon glyph={Ico.check} />
                  {busy === "save" ? "saving…" : "save"}
                </button>
                <button
                  class="ico-btn"
                  onClick={() => startEdit("episode")}
                  title="reset to saved json"
                >
                  <Icon glyph={Ico.undo} />
                  reset
                </button>
                <button class="ico-btn" onClick={() => setEditing("")}>
                  <Icon glyph={Ico.close} />
                  cancel
                </button>
              </>
            ) : (
              <button
                class="ico-btn"
                disabled={!episodeDoc}
                onClick={() => startEdit("episode")}
              >
                <Icon glyph={Ico.pencil} />
                edit
              </button>
            )}
          </div>
          {editing === "episode" ? (
            <textarea
              class="mono"
              rows={10}
              value={draft}
              onInput={(e) => setDraft((e.target as HTMLTextAreaElement).value)}
            />
          ) : episodeDoc ? (
            <>
              <p>{episodeDoc.summary ?? ""}</p>
              <ul>
                {(episodeDoc.beats ?? []).map((b) => (
                  <li key={b}>{b}</li>
                ))}
              </ul>
              {episodeDoc.tweaks ? (
                <p class="muted">
                  planned:{s.mode === "story" ? " ~" : ` text budget ${episodeDoc.tweaks.text_share ?? "?"}% · ~`}
                  {episodeDoc.tweaks.cuts ?? "?"} camera cuts ·{" "}
                  {episodeDoc.tweaks.character_pct ?? "?"}% character presence
                </p>
              ) : null}
              <details style={{ marginTop: "8px" }}>
                <summary class="muted">raw json</summary>
                <div class="textpanel mono" style={{ marginTop: "6px" }}>
                  {episodeSummaryRaw}
                </div>
              </details>
            </>
          ) : episodeSummaryRaw ? (
            <p class="muted">{episodeSummaryRaw}</p>
          ) : (
            <p class="muted">loading…</p>
          )}
        </Card>
      ) : null}
      {selected && captureRaw ? (
        <Card title="llm prompts" icon={<Icon glyph={Ico.robot} />}>
          <details>
            <summary>episode-summary llm request (what generated this guideline)</summary>
            <div style={{ marginTop: "6px" }}>
              <CaptureJson text={captureRaw} />
            </div>
          </details>
        </Card>
      ) : null}
      <ErrorText error={error} />
    </>
  );
}

/**
 * Prompt-authoring surface for a season: per-episode prompt/caption text
 * artifacts and the director LLM request captures. The guides (bible +
 * per-episode guidelines) live on the guides tab; prompts consume them.
 */
function PromptsTab(props: {
  status: SeasonStatus;
  reload: () => void;
  liveRun: RunStatus | null;
  setLiveRun: (r: RunStatus | null) => void;
}) {
  const s = props.status;
  // same contract as GuidesTab/VideosTab: the live run blocks a second one
  const runBusy = Boolean(props.liveRun && !isTerminal(props.liveRun));
  const [selected, setSelected] = useState<string>("");
  const [promptText, setPromptText] = useState("");
  const [captionText, setCaptionText] = useState("");
  const [directorRaw, setDirectorRaw] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<"" | "prompt" | "caption">("");
  const [draft, setDraft] = useState("");
  // row delete is a two-step action: first click arms, second click deletes
  const [confirmDel, setConfirmDel] = useState("");
  const loadSeqRef = useRef(0);

  const load = useCallback(
    (episode: string) => {
      const seq = ++loadSeqRef.current; // drops late responses when switching fast
      setPromptText("");
      setCaptionText("");
      setDirectorRaw("");
      setEditing("");
      setDraft("");
      setError("");
      if (!episode) return;
      api
        .promptText(s.account, s.season, episode)
        .then((t) => {
          if (loadSeqRef.current === seq) setPromptText(t);
        })
        .catch(() => {
          if (loadSeqRef.current === seq) setPromptText("(no prompt file - run prompts)");
        });
      api
        .captionText(s.account, s.season, episode)
        .then((t) => {
          if (loadSeqRef.current === seq) setCaptionText(t);
        })
        .catch(() => {
          if (loadSeqRef.current === seq) setCaptionText("(no caption file - run captions)");
        });
      // the real LLM payload lives as an llm-request-*.json capture in
      // prompt/; identify this episode's director call by marker phrase
      (async () => {
        try {
          const files = await api.listArtifacts(s.account, s.season);
          const caps = files
            .filter((f) => f.path.startsWith("prompt/llm-request-"))
            .sort((a, b) => (a.path < b.path ? 1 : -1)); // newest first
          for (const f of caps) {
            const text = await api.artifactText(s.account, s.season, f.path);
            if (text.includes(`Episode ${episode} is song seconds`)) {
              if (loadSeqRef.current === seq) setDirectorRaw(text);
              return;
            }
          }
          if (loadSeqRef.current === seq) setDirectorRaw("");
        } catch {
          if (loadSeqRef.current === seq) setDirectorRaw("");
        }
      })();
    },
    [s.account, s.season]
  );

  function selectRow(ep: SeasonStatus["episodes"][number]) {
    setSelected(ep.id === selected ? "" : ep.id);
    setConfirmDel("");
    load(ep.id === selected ? "" : ep.id);
  }

  /** Re-create one episode: a forced prompts run scoped to it, then its caption. */
  async function regenerateEpisode(episode: string) {
    setBusy(`regen:${episode}`);
    setError("");
    try {
      const promptRun = await api.startRun(s.account, s.season, {
        workflow: "prompts",
        episodes: episode,
        force: true,
      });
      props.setLiveRun(promptRun);
      const first = await pollRun(promptRun.id, undefined, 1500);
      if (first.status !== "succeeded") {
        throw new Error(`${episode}: ${first.error || first.status}`);
      }
      const captionRun = await api.startRun(s.account, s.season, {
        workflow: "caption",
        episodes: episode,
        force: true,
      });
      props.setLiveRun(captionRun);
      const second = await pollRun(captionRun.id, undefined, 1500);
      if (second.status !== "succeeded") {
        throw new Error(`${episode}: ${second.error || second.status}`);
      }
      if (selected === episode) load(episode);
      props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  /** Delete one episode's prompt (plus its caption); prompts run re-creates it. */
  async function deleteEpisodePrompt(episode: string) {
    setError("");
    try {
      await api.deletePrompt(s.account, s.season, episode);
      if (selected === episode) {
        setSelected("");
        load("");
      }
      props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setConfirmDel("");
    }
  }

  async function regenerate(kind: "prompts" | "caption") {
    setBusy(kind);
    setError("");
    try {
      const run0 = await api.startRun(s.account, s.season, { workflow: kind, force: true });
      props.setLiveRun(run0);
      const final = await pollRun(run0.id, undefined, 1500);
      // a failed run must surface here too (same contract as regenerateGuides)
      if (final.status !== "succeeded") throw new Error(final.error || `${kind} run ${final.status}`);
      load(selected);
      props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  function startEdit(kind: "prompt" | "caption") {
    setEditing(kind);
    setDraft(kind === "prompt" ? promptText : captionText);
    setError("");
  }

  async function saveEdit() {
    if (!selected) return;
    setBusy("save");
    setError("");
    try {
      if (editing === "prompt") {
        await api.putPrompt(s.account, s.season, selected, draft);
        setPromptText(draft);
      } else if (editing === "caption") {
        await api.putCaption(s.account, s.season, selected, draft);
        setCaptionText(draft);
      }
      setEditing("");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <>
      <EpisodeTable
        episodes={s.episodes}
        selected={selected}
        onSelect={selectRow}
        markers={["prompt", "caption"]}
        renderActions={(ep) => (
          <>
            <button
              class="ico-btn small"
              disabled={Boolean(busy) || runBusy}
              title="re-create this episode's prompt and caption"
              onClick={(e) => {
                e.stopPropagation();
                void regenerateEpisode(ep.id);
              }}
            >
              <Icon glyph={Ico.refresh} />
            </button>
            <button
              class={`ico-btn small${confirmDel === ep.id ? " stop" : ""}`}
              disabled={Boolean(busy)}
              title={
                confirmDel === ep.id
                  ? "click again to delete the prompt and caption"
                  : "delete this episode's prompt and caption"
              }
              onClick={(e) => {
                e.stopPropagation();
                if (confirmDel === ep.id) void deleteEpisodePrompt(ep.id);
                else setConfirmDel(ep.id);
              }}
            >
              {confirmDel === ep.id ? "confirm" : <Icon glyph={Ico.trash} />}
            </button>
          </>
        )}
      />
      {selected ? (
        <Card title="prompt" icon={<Icon glyph={Ico.text} />}>
          <div class="row" style={{ margin: "0 0 10px" }}>
            <button class="ico-btn" disabled={Boolean(busy) || runBusy} onClick={() => regenerate("prompts")}>
              <Icon glyph={Ico.refresh} />
              {busy === "prompts" ? "regenerating…" : "regenerate prompt"}
            </button>
            {editing === "prompt" ? (
              <>
                {draft !== promptText ? <span class="muted">• unsaved changes</span> : null}
                <button class="accent ico-btn" disabled={Boolean(busy)} onClick={saveEdit}>
                  <Icon glyph={Ico.check} />
                  {busy === "save" ? "saving…" : "save"}
                </button>
                <button class="ico-btn" onClick={() => startEdit("prompt")} title="reset to saved text">
                  <Icon glyph={Ico.undo} />
                  reset
                </button>
                <button class="ico-btn" onClick={() => setEditing("")}>
                  <Icon glyph={Ico.close} />
                  cancel
                </button>
              </>
            ) : (
              <button class="ico-btn" onClick={() => startEdit("prompt")}>
                <Icon glyph={Ico.pencil} />
                edit
              </button>
            )}
          </div>
          {editing === "prompt" ? (
            <textarea
              class="mono"
              rows={12}
              value={draft}
              onInput={(e) => setDraft((e.target as HTMLTextAreaElement).value)}
            />
          ) : (
            <>
              <PromptHeader
                text={promptText}
                file={`${s.account}/${s.season}/prompt/${s.season}-${selected}.txt`}
              />
              <PromptSegments body={promptBody(promptText)} />
            </>
          )}
        </Card>
      ) : null}
      {selected ? (
        <Card title="caption" icon={<Icon glyph={Ico.text} />}>
          <div class="row" style={{ margin: "0 0 10px" }}>
            <button class="ico-btn" disabled={Boolean(busy) || runBusy} onClick={() => regenerate("caption")}>
              <Icon glyph={Ico.refresh} />
              {busy === "caption" ? "regenerating…" : "regenerate caption"}
            </button>
            {editing === "caption" ? (
              <>
                {draft !== captionText ? <span class="muted">• unsaved changes</span> : null}
                <button class="accent ico-btn" disabled={Boolean(busy)} onClick={saveEdit}>
                  <Icon glyph={Ico.check} />
                  {busy === "save" ? "saving…" : "save"}
                </button>
                <button class="ico-btn" onClick={() => startEdit("caption")} title="reset to saved text">
                  <Icon glyph={Ico.undo} />
                  reset
                </button>
                <button class="ico-btn" onClick={() => setEditing("")}>
                  <Icon glyph={Ico.close} />
                  cancel
                </button>
              </>
            ) : (
              <button class="ico-btn" onClick={() => startEdit("caption")}>
                <Icon glyph={Ico.pencil} />
                edit
              </button>
            )}
          </div>
          {editing === "caption" ? (
            <textarea
              class="mono"
              rows={6}
              value={draft}
              onInput={(e) => setDraft((e.target as HTMLTextAreaElement).value)}
            />
          ) : (
            <div class="textpanel mono">{captionText}</div>
          )}
        </Card>
      ) : null}
      {selected && directorRaw ? (
        <Card title="llm prompts" icon={<Icon glyph={Ico.robot} />}>
          <details>
            <summary>director llm request (what generated the episode prompt)</summary>
            <div style={{ marginTop: "6px" }}>
              <CaptureJson text={directorRaw} />
            </div>
          </details>
        </Card>
      ) : null}
      <ErrorText error={error} />
    </>
  );
}

/** Standalone table for videos that do not belong to an episode row: the
 *  full concat, raw provider renders, and files no manifest entry claims.
 *  Rows behave like the episode table's: click selects and plays the file. */
function ExtraVideoTable(props: {
  title: string;
  icon: IcoGlyph;
  rows: SeasonStatus["videos"];
  selected: string;
  onPick: (name: string) => void;
}) {
  if (props.rows.length === 0) return null;
  return (
    <Card title={props.title} icon={<Icon glyph={props.icon} />}>
      <table class="video-table">
        <thead>
          <tr>
            <th>file</th>
            <th>state</th>
            <th>size</th>
          </tr>
        </thead>
        <tbody>
          {props.rows.map((v) => (
            <tr
              key={v.name}
              class={v.name === props.selected ? "active" : ""}
              tabIndex={0}
              role="button"
              aria-pressed={v.name === props.selected}
              onClick={() => props.onPick(v.name)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  props.onPick(v.name);
                }
              }}
            >
              <td class="mono">{v.name}</td>
              <td>
                <Badge state={v.state} />
              </td>
              <td class="mono">{Math.round(v.size / 1024 / 1024)} MB</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function VideosTab(props: {
  status: SeasonStatus;
  reload: () => void;
  liveRun: RunStatus | null;
  setLiveRun: (r: RunStatus | null) => void;
}) {
  const s = props.status;
  const [selected, setSelected] = useState<string>("");
  const [requestText, setRequestText] = useState("");
  const [responseText, setResponseText] = useState("");
  const [error, setError] = useState("");
  // row delete is a two-step action: first click arms, second click deletes
  const [confirmDel, setConfirmDel] = useState("");
  // no second render/delete while a run for this season is in flight
  const runBusy = Boolean(props.liveRun && !isTerminal(props.liveRun));
  // inline playback for episodes that already have a rendered video
  const [playing, setPlaying] = useState("");
  const [videoSrc, setVideoSrc] = useState("");
  const [videoError, setVideoError] = useState("");
  // playback sizing: 1:1 pixels, full card width, viewport-fit, or 50% viewport
  const [fitMode, setFitMode] = useState<VideoFit>("actual");
  // remembered across sessions so the preferred size sticks
  useEffect(() => {
    try {
      const stored = localStorage.getItem("video-fit");
      if (stored === "actual" || stored === "full" || stored === "viewport" || stored === "half") {
        setFitMode(stored);
      }
    } catch {
      /* storage unavailable: default size is fine */
    }
  }, []);
  const chooseFit = (mode: VideoFit) => {
    setFitMode(mode);
    try {
      localStorage.setItem("video-fit", mode);
    } catch {
      /* best-effort */
    }
  };

  /** Fit-option icon buttons shown next to the video heading. */
  const fitButtons = (
    <span class="fit-buttons" role="group" aria-label="video size">
      {(
        [
          ["actual", "1:1", "actual size - no scaling"],
          ["full", Ico.expandHorizontal, "full card width"],
          ["viewport", Ico.fullscreen, "fit viewport height"],
          ["half", Ico.expandVertical, "half-viewport height"],
        ] as [VideoFit, string, string][]
      ).map(([mode, glyph, label]) => (
        <button
          key={mode}
          type="button"
          class={`ico-btn fit-button small${fitMode === mode ? " active" : ""}`}
          aria-pressed={fitMode === mode}
          title={label}
          onClick={() => chooseFit(mode)}
        >
          {/* PUA glyph -> icon component; plain label text ("1:1") stays as-is */}
          {(glyph.codePointAt(0) ?? 0) >= 0xf0000 ? <Icon glyph={glyph} /> : glyph}
        </button>
      ))}
    </span>
  );

  const loadSeqRef = useRef(0);

  const load = useCallback(
    (episode: string) => {
      const seq = ++loadSeqRef.current; // drops late responses when switching episodes fast
      setRequestText("");
      setResponseText("");
      setError("");
      setPlaying("");
      if (!episode) return;
      // provider wire captures load automatically so the section cards show
      // their content right away (no toggle needed - sections collapse)
      const wire = ((s.episodes.find((item) => item.id === episode)?.video ?? {}) as Record<
        string,
        unknown
      >);
      if (wire.wire_request) {
        api
          .requestJson(s.account, s.season, episode)
          .then((text) => {
            if (loadSeqRef.current === seq) setRequestText(text);
          })
          .catch(() => {
            if (loadSeqRef.current === seq) setRequestText("(no captured request)");
          });
      }
      if (wire.wire_response) {
        api
          .responseJson(s.account, s.season, episode)
          .then((text) => {
            if (loadSeqRef.current === seq) setResponseText(text);
          })
          .catch(() => {
            if (loadSeqRef.current === seq) setResponseText("(no captured response)");
          });
      }
    },
    [s.account, s.season, s.episodes]
  );

  /** A wire request exists when the manifest entry carries wire_request. */
  function hasRequest(episode: string): boolean {
    const ep = s.episodes.find((item) => item.id === episode);
    const v = (ep?.video ?? {}) as Record<string, unknown>;
    return Boolean(v.wire_request);
  }

  /** A wire response was captured when the manifest entry carries one. */
  function hasResponse(episode: string): boolean {
    const ep = s.episodes.find((item) => item.id === episode);
    const v = (ep?.video ?? {}) as Record<string, unknown>;
    return Boolean(v.wire_response);
  }

  /** Per-episode provider/model/credits summary for the table column. */
  function providerLabel(v: Record<string, unknown>): string {
    const provider = typeof v.provider === "string" ? v.provider : "";
    const model = typeof v.model === "string" ? v.model : "";
    const credits = typeof v.credits === "number" ? v.credits : null;
    const line = [provider, model].filter(Boolean).join(" / ");
    return credits === null ? line || "—" : `${line || "—"} · ${credits} cr`;
  }

  /** Tooltip for the provider column: request id and run timing. */
  function providerTitle(v: Record<string, unknown>): string {
    const bits: string[] = [];
    if (v.request_id) bits.push(`request ${String(v.request_id)}`);
    if (typeof v.started_at === "string" && v.started_at) bits.push(`started ${v.started_at}`);
    if (typeof v.finished_at === "string" && v.finished_at) bits.push(`finished ${v.finished_at}`);
    return bits.join(" · ");
  }

  /** Playable video file name for an episode, or "" when it has no video yet.
   *  The videos list is the source of truth for what is actually playable and
   *  now includes raw renders: an episode is playable as soon as its provider
   *  render lands, well before dlss/finalize deliver the final file. */
  function videoFile(episode: string): string {
    const ep = s.episodes.find((item) => item.id === episode);
    const v = (ep?.video ?? {}) as Record<string, unknown>;
    const file = typeof v.file === "string" ? v.file : "";
    return file && s.videos.some((candidate) => candidate.name === file) ? file : "";
  }

  /** Re-render one episode: a forced video run scoped to it. */
  async function redoEpisode(episode: string) {
    setError("");
    try {
      const run0 = await api.startRun(s.account, s.season, {
        workflow: "video",
        episodes: episode,
        force: true,
      });
      props.setLiveRun(run0);
      const final = await pollRun(run0.id, undefined, 1500);
      props.reload();
      if (final.status !== "succeeded") {
        setError(`${episode}: ${final.error || final.status}`);
      }
    } catch (err) {
      setError((err as Error).message);
    }
  }

  /** Delete one episode's video (delivered file + raw render). */
  async function deleteEpisodeVideo(episode: string) {
    const file = videoFile(episode);
    if (!file) return;
    setError("");
    try {
      await api.deleteVideo(s.account, s.season, file);
      setConfirmDel("");
      if (selected === episode || selected === file) {
        setSelected("");
        setPlaying("");
      }
      props.reload();
    } catch (err) {
      setError((err as Error).message);
      setConfirmDel("");
    }
  }

  /** Sane per-episode state for the badge: file state wins over manifest states. */
  function episodeState(ep: SeasonStatus["episodes"][number]): string {
    const v = (ep.video ?? {}) as Record<string, unknown>;
    const file = videoFile(ep.id);
    const vf = file ? s.videos.find((candidate) => candidate.name === file) : undefined;
    if (vf) return vf.state;
    return (
      (typeof v.compress === "string" && v.compress) ||
      (typeof v.status === "string" && v.status) ||
      "none"
    );
  }

  /** One row click = select + load texts + auto-open the player when a file exists. */
  function selectRow(ep: SeasonStatus["episodes"][number]) {
    setSelected(ep.id);
    setConfirmDel("");
    load(ep.id); // load() clears playing first; final setPlaying wins within the batch
    setPlaying(videoFile(ep.id));
  }

  function selectFile(name: string) {
    setSelected(name);
    setConfirmDel("");
    load("");
    setPlaying(name);
  }

  // blob-fetch playback under bearer auth (a <video src> can't send headers)
  useEffect(() => {
    setVideoSrc("");
    setVideoError("");
    if (!playing) return;
    let cancelled = false;
    let objectUrl = "";
    api
      .fetchVideoBlobUrl(s.account, s.season, playing)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setVideoSrc(url);
      })
      .catch((err: Error) => {
        if (!cancelled) setVideoError(err.message);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      // the revoked URL is dead: clearing it here (not only at the start of the
      // next run) keeps <video src> from pointing at a revoked blob when the
      // user hides and re-opens the player for the same file
      setVideoSrc("");
      setVideoError("");
    };
  }, [playing, s.account, s.season]);

  // technical details (resolution/codec/duration/bitrate) of the selected video
  const [videoDetail, setVideoDetail] = useState<VideoInfo | null>(null);
  const [videoDetailError, setVideoDetailError] = useState("");

  const selEp = s.episodes.find((ep) => ep.id === selected);
  const selV = ((selEp?.video ?? {}) as Record<string, unknown>);
  const selFile = selected && !selEp ? s.videos.find((v) => v.name === selected) : undefined;
  const detailName = videoFile(selected) || selFile?.name || "";

  useEffect(() => {
    setVideoDetail(null);
    setVideoDetailError("");
    if (!detailName) return undefined;
    let cancelled = false;
    api
      .getVideoInfo(s.account, s.season, detailName)
      .then((info) => {
        if (!cancelled) setVideoDetail(info);
      })
      .catch((err: Error) => {
        if (!cancelled) setVideoDetailError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [detailName, s.account, s.season]);

  // stamp() is module-scope (shared with AudioTab)

  // while a run is in flight the status is being polled in SeasonView, so
  // episode videos show up here as soon as each one finishes
  const liveProgress = props.liveRun?.progress;

  // the season's videos split by type: per-episode finals stay in the
  // episode table; everything else (the full concat, raw provider renders,
  // files no manifest entry claims) gets its own table below
  const episodeFiles = new Set(s.episodes.map((ep) => videoFile(ep.id)).filter(Boolean));
  const extraVideos = s.videos.filter((v) => !episodeFiles.has(v.name));
  const fullVideos = extraVideos.filter((v) => v.where === "full");
  const rawRenders = extraVideos.filter((v) => v.where === "raw");
  const untrackedVideos = extraVideos.filter((v) => v.where !== "full" && v.where !== "raw");

  return (
    <>
      {props.liveRun && !isTerminal(props.liveRun) ? (
        <div class="run-livebar">
          <span class="muted">
            run {props.liveRun.id} ({props.liveRun.workflow}) in progress
            {liveProgress ? ` — ${liveProgress.done}/${liveProgress.total}${liveProgress.label ? ` ${liveProgress.label}` : ""}` : ""}
          </span>
          {liveProgress ? <RunProgressBar progress={liveProgress} /> : null}
        </div>
      ) : null}
      {selEp || selFile ? (
        <Card title="view player" icon={<Icon glyph={Ico.play} />}>
          {detailName ? (
            <>
              {/* one meta row on top: file meta left, size/fit controls
                  + hide button on the right */}
              <div class="video-overlay-top">
                {selFile ? (
                  <>
                    <span class="mono muted">
                      {selFile.name} · {Math.round(selFile.size / 1024 / 1024)} MB
                    </span>
                    <Badge state={selFile.state} />
                  </>
                ) : (
                  <span />
                )}
                <span class="video-overlay-right">
                  {fitButtons}
                  <button class="subtle small ico-btn" onClick={() => setPlaying("")}>
                    <Icon glyph={Ico.eyeOff} />
                    hide video
                  </button>
                </span>
              </div>
              {videoError ? (
                <ErrorText error={videoError} />
              ) : videoSrc ? (
                <div class="video-native">
                  <video key={videoSrc} class={`video-fit-${fitMode}`} controls src={videoSrc} />
                </div>
              ) : (
                <p class="muted">loading video…</p>
              )}
            </>
          ) : (
            <div class="video-controls-row">
              <div class="row">
                <button class="ico-btn" onClick={() => setPlaying(videoFile(selected))}>
                  <Icon glyph={Ico.play} />
                  play {videoFile(selected)}
                </button>
              </div>
            </div>
          )}
        </Card>
      ) : null}
      <ExtraVideoTable title="full video" icon={Ico.film} rows={fullVideos} selected={selected} onPick={selectFile} />
      {detailName ? (
        <Card title="video details" icon={<Icon glyph={Ico.fileVideo} />}>
          {videoDetailError ? (
            <ErrorText error={videoDetailError} />
          ) : videoDetail ? (
            <table class="kv">
              <tbody>
                <tr>
                  <td>file</td>
                  <td class="mono">{detailName}</td>
                </tr>
                {videoDetail.format_name ? (
                  <tr>
                    <td>container</td>
                    <td class="mono">{videoDetail.format_name}</td>
                  </tr>
                ) : null}
                {videoDetail.duration ? (
                  <tr>
                    <td>duration</td>
                    <td class="mono">{stamp(Number(videoDetail.duration))}</td>
                  </tr>
                ) : null}
                {videoDetail.video_width && videoDetail.video_height ? (
                  <tr>
                    <td>resolution</td>
                    <td class="mono">
                      {videoDetail.video_width}×{videoDetail.video_height}
                      {videoDetail.video_fps
                        ? ` @ ${videoDetail.video_fps.toFixed(2)} fps`
                        : ""}
                    </td>
                  </tr>
                ) : null}
                {videoDetail.video_codec_name ? (
                  <tr>
                    <td>video codec</td>
                    <td class="mono">{videoDetail.video_codec_name}</td>
                  </tr>
                ) : null}
                {videoDetail.audio_codec_name ? (
                  <tr>
                    <td>audio codec</td>
                    <td class="mono">
                      {videoDetail.audio_codec_name}
                      {videoDetail.audio_sample_rate
                        ? ` @ ${videoDetail.audio_sample_rate} Hz`
                        : ""}
                      {videoDetail.audio_channels
                        ? ` · ${videoDetail.audio_channels} ch`
                        : ""}
                    </td>
                  </tr>
                ) : null}
                <tr>
                  <td>bitrate</td>
                  <td class="mono">
                    {formatBitrate(videoDetail.bit_rate)}
                    {videoDetail.size ? ` · ${Math.round(Number(videoDetail.size) / 1024 / 1024)} MB` : ""}
                  </td>
                </tr>
              </tbody>
            </table>
          ) : (
            <p class="muted">probing video…</p>
          )}
        </Card>
      ) : null}
      <Card title="episode videos" icon={<Icon glyph={Ico.video} />}>
        {s.episodes.length === 0 ? (
          <p class="muted">no analysis yet — run “audio” in the workspace tab.</p>
        ) : (
          <>
            <EpisodeTimeline episodes={s.episodes} selected={selected} onSelect={selectRow} />
            <table class="video-table">
            <thead>
              <tr>
                <th>episode</th>
                <th>from</th>
                <th>to</th>
                <th>len</th>
                <th>state</th>
                <th>provider</th>
                <th>size</th>
                <th>file</th>
                <th>error</th>
                <th>actions</th>
              </tr>
            </thead>
            <tbody>
              {s.episodes.map((ep) => {
                const file = videoFile(ep.id);
                const vf = file ? s.videos.find((candidate) => candidate.name === file) : undefined;
                const v = (ep.video ?? {}) as Record<string, unknown>;
                const err =
                  (typeof v.compress_error === "string" && v.compress_error) ||
                  (typeof v.error === "string" && v.error) ||
                  "";
                return (
                  <tr
                    key={ep.id}
                    class={ep.id === selected ? "active" : ""}
                    tabIndex={0}
                    role="button"
                    aria-pressed={ep.id === selected}
                    onClick={() => selectRow(ep)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        selectRow(ep);
                      }
                    }}
                  >
                    <td>{ep.id}</td>
                    <td class="mono">{stamp(ep.start)}</td>
                    <td class="mono">{stamp(ep.end)}</td>
                    <td class="mono">{(ep.end - ep.start).toFixed(1)}s</td>
                    <td>
                      <Badge state={episodeState(ep)} />
                    </td>
                    <td class="mono" title={providerTitle(v)}>
                      {providerLabel(v)}
                    </td>
                    <td class="mono">
                      {vf ? `${Math.round(vf.size / 1024 / 1024)} MB` : "—"}
                    </td>
                    <td class="mono" title={file || undefined}>
                      {file || "no video"}
                    </td>
                    <td class="error-cell" title={err || undefined}>
                      {err}
                    </td>
                    <td class="row-actions">
                      <button
                        class="ico-btn small"
                        disabled={runBusy}
                        title="re-render this episode with the provider"
                        onClick={(e) => {
                          e.stopPropagation();
                          void redoEpisode(ep.id);
                        }}
                      >
                        <Icon glyph={Ico.redo} />
                      </button>
                      {file ? (
                        <button
                          class={`ico-btn small${confirmDel === ep.id ? " stop" : ""}`}
                          disabled={runBusy}
                          title={
                            confirmDel === ep.id
                              ? "click again to delete the video and its raw render"
                              : "delete this episode's video"
                          }
                          onClick={(e) => {
                            e.stopPropagation();
                            if (confirmDel === ep.id) void deleteEpisodeVideo(ep.id);
                            else setConfirmDel(ep.id);
                          }}
                        >
                          {confirmDel === ep.id ? "confirm" : <Icon glyph={Ico.trash} />}
                        </button>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
            </table>
          </>
        )}
      </Card>
          <ExtraVideoTable title="provider videos" icon={Ico.video} rows={rawRenders} selected={selected} onPick={selectFile} />
          <ExtraVideoTable title="untracked files" icon={Ico.fileVideo} rows={untrackedVideos} selected={selected} onPick={selectFile} />
          {selEp ? (
            <Card title="provider details" icon={<Icon glyph={Ico.network} />}>
              <table class="kv">
                <tbody>
                  <tr>
                    <td>state</td>
                    <td>
                      <Badge state={episodeState(selEp)} />
                    </td>
                  </tr>
                  {typeof selV.provider === "string" && selV.provider ? (
                    <tr>
                      <td>provider</td>
                      <td>
                        {selV.provider} / {typeof selV.model === "string" ? selV.model : ""}
                      </td>
                    </tr>
                  ) : null}
                  {selV.request_id ? (
                    <tr>
                      <td>request</td>
                      <td class="mono">{String(selV.request_id)}</td>
                    </tr>
                  ) : null}
                  {typeof selV.credits === "number" ? (
                    <tr>
                      <td>credits</td>
                      <td>{String(selV.credits)}</td>
                    </tr>
                  ) : null}
                  {typeof selV.started_at === "string" && selV.started_at ? (
                    <tr>
                      <td>started</td>
                      <td class="mono">{selV.started_at}</td>
                    </tr>
                  ) : null}
                  {typeof selV.finished_at === "string" && selV.finished_at ? (
                    <tr>
                      <td>finished</td>
                      <td class="mono">{selV.finished_at}</td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </Card>
          ) : null}
          {selEp && hasRequest(selected) ? (
            <Card title="provider request" icon={<Icon glyph={Ico.upload} />}>
              {requestText ? (
                <JsonPanel text={requestText} />
              ) : (
                <p class="muted">loading request…</p>
              )}
            </Card>
          ) : null}
          {selEp && hasResponse(selected) ? (
            <Card title="provider response" icon={<Icon glyph={Ico.download} />}>
              {responseText ? (
                <JsonPanel text={responseText} />
              ) : (
                <p class="muted">loading response…</p>
              )}
            </Card>
          ) : null}
      <ConfigCard account={s.account} season={s.season} />
      <ErrorText error={error} />
    </>
  );
}

type DlssNrKey =
  | "dlss_nr_intensity"
  | "dlss_nr_colour"
  | "dlss_nr_local_tone"
  | "dlss_nr_skin_structure";

/** dlss NeuralRender knobs exposed in the dlss tab: [config key, label,
 *  tooltip]; each runs on a 0..2 slider with the pipeline default at 1. */
const DLSS_NR_KNOBS: Array<[DlssNrKey, string, string]> = [
  ["dlss_nr_intensity", "intensity", "Enhancement intensity"],
  ["dlss_nr_colour", "colour", "Colour strength"],
  ["dlss_nr_local_tone", "local tone", "Local contrast tone"],
  ["dlss_nr_skin_structure", "skin structure", "Skin detail strength"],
];

/** Overlay placements the watermark tab can pick (mirrors the backend
 *  config.WATERMARK_POSITIONS list, including the seeded-random choice). */
const WATERMARK_POSITIONS: readonly string[] = [
  "top/left",
  "top/center",
  "top/right",
  "center",
  "bottom/left",
  "bottom/center",
  "bottom/right",
  "random",
];

/** Radio-button option group in the shared field layout (the dlss tab uses
 *  it for its discrete knob values instead of a dropdown). */
function OptionRadios(props: {
  label: string;
  value: string;
  options: string[];
  onInput: (v: string) => void;
}) {
  // a stored value outside the preset list stays selectable (config may
  // carry hand-edited values); it is pinned as the first option
  const opts = props.options.includes(props.value)
    ? props.options
    : [props.value, ...props.options];
  return (
    <div class="field">
      <label>{props.label}</label>
      <div class="radio-group" role="radiogroup" aria-label={props.label}>
        {opts.map((opt) => (
          <label class="radio-pill">
            <input
              type="radio"
              name={props.label}
              value={opt}
              checked={props.value === opt}
              onChange={() => props.onInput(opt)}
            />
            {opt}
          </label>
        ))}
      </div>
    </div>
  );
}

/** Local-GPU enhancement settings for the dlss step (docs/PLAN-7.md). */
function DlssTab(props: {
  status: SeasonStatus;
  reload: () => void;
  liveRun: RunStatus | null;
  setLiveRun: (r: RunStatus | null) => void;
}) {
  const s = props.status;
  const [cfg, setCfg] = useState<SeasonConfig | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [saveNote, setSaveNote] = useState("");
  const runBusy = Boolean(props.liveRun && !isTerminal(props.liveRun));

  useEffect(() => {
    api
      .getSeasonConfig(s.account, s.season)
      .then(setCfg)
      .catch((err: Error) => setError(err.message));
    api
      .getSettings()
      .then(setSettings)
      .catch(() => setSettings(null));
  }, [s.account, s.season]);

  function set<K extends keyof SeasonConfig>(key: K, value: SeasonConfig[K]) {
    setCfg((prev) => (prev ? { ...prev, [key]: value } : prev));
  }

  const opsSlots = [0, 1, 2].map((i) => (cfg ? (cfg.dlss_ops[i] ?? "") : ""));
  const opNames: Record<string, string> = {
    n: "neural render",
    f: "frame gen",
    s: "superres",
  };

  /** The ops string is the chain and its characters are the slots: slot i
   *  picks which op runs at stage i (left first). Picking an op that is
   *  already scheduled elsewhere SWAPS the two stages, so the chain keeps its
   *  length and membership (filtering the duplicate out silently dropped a
   *  stage and re-labelled the slots behind it). */
  function setSlot(index: number, op: string) {
    if (!cfg) return;
    const slots = [0, 1, 2].map((i) => cfg.dlss_ops[i] ?? "");
    const other = op ? slots.findIndex((c, i) => c === op && i !== index) : -1;
    if (other >= 0) {
      [slots[index], slots[other]] = [slots[other], slots[index]];
    } else {
      slots[index] = op;
    }
    set("dlss_ops", slots.join(""));
  }

  /** Only the dlss keys this tab owns: a full-object PUT would clobber newer
   *  server-side values with this stale snapshot. */
  function dlssKeys(source: SeasonConfig) {
    return {
      dlss_ops: source.dlss_ops,
      dlss_vsr_scale: source.dlss_vsr_scale,
      dlss_fg_factor: source.dlss_fg_factor,
      dlss_nr_intensity: source.dlss_nr_intensity,
      dlss_nr_colour: source.dlss_nr_colour,
      dlss_nr_local_tone: source.dlss_nr_local_tone,
      dlss_nr_skin_structure: source.dlss_nr_skin_structure,
    };
  }

  async function save() {
    if (!cfg) return;
    setBusy("save");
    setError("");
    setSaveNote("");
    try {
      const res = await api.putSeasonConfig(s.account, s.season, dlssKeys(cfg));
      setSaveNote(res.message);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  /** Save the edited options, then run the dlss step for the season; the
   *  workflow skips episodes whose sidecar already matches. */
  async function runDlss() {
    setBusy("run");
    setError("");
    try {
      if (cfg) await api.putSeasonConfig(s.account, s.season, dlssKeys(cfg));
      const run0 = await api.startRun(s.account, s.season, { workflow: "dlss" });
      props.setLiveRun(run0);
      const final = await pollRun(run0.id, undefined, 1500);
      props.reload();
      if (final.status !== "succeeded") {
        setError(final.error || final.status);
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  if (!cfg) {
    return error ? <ErrorText error={error} /> : <p class="muted">loading…</p>;
  }

  return (
    <Card title="dlss" icon={<Icon glyph={Ico.sparkles} />}>
      <div class="field-row">
        {["1", "2", "3"].map((idx, i) => (
          <div class="field" key={idx} title="Slots define the execution order; stage 1 runs first">
            <label>stage {idx}</label>
            <select
              value={opsSlots[i]}
              onChange={(e) => setSlot(i, (e.target as HTMLSelectElement).value)}
            >
              <option value="">off</option>
              <option value="n">n · neural render</option>
              <option value="f">f · frame gen</option>
              <option value="s">s · superres</option>
            </select>
          </div>
        ))}
      </div>
      <p class="muted">
        chain:{" "}
        {opsSlots.filter(Boolean).map((o) => opNames[o]).join(" → ") || "off"}
      </p>
      {opsSlots.includes("n") ? (
        <section class="dlss-section">
          <h3>neural render</h3>
          {DLSS_NR_KNOBS.map(([key, label, title]) => (
            <RangeField
              key={key}
              label={`${label} ${(cfg[key] ?? 1).toFixed(2)}`}
              title={title}
              value={String(cfg[key] ?? 1)}
              min={0}
              max={2}
              step={0.05}
              onInput={(v) => set(key, Number(v))}
            />
          ))}
        </section>
      ) : null}
      {opsSlots.includes("s") ? (
        <section class="dlss-section">
          <h3>superres</h3>
          <OptionRadios
            label="scale"
            value={String(cfg.dlss_vsr_scale)}
            options={["1.5", "2", "4"]}
            onInput={(v) => set("dlss_vsr_scale", Number(v))}
          />
        </section>
      ) : null}
      {opsSlots.includes("f") ? (
        <section class="dlss-section">
          <h3>frame gen</h3>
          <OptionRadios
            label="factor"
            value={String(cfg.dlss_fg_factor)}
            options={["2", "4"]}
            onInput={(v) => set("dlss_fg_factor", Number(v))}
          />
        </section>
      ) : null}
      <p class="muted">
        device: {settings?.device || "auto"} · encoder: {settings?.codec ?? "av1"} @
        quality {settings?.codec_quality ?? 5} (settings) · enhances the raw
        renders in video/raw/ before finalize re-muxes and compresses them
      </p>
      <div class="row" style={{ marginTop: "12px" }}>
        <button
          class="accent ico-btn"
          type="button"
          disabled={busy !== "" || runBusy}
          onClick={save}
        >
          <Icon glyph={Ico.check} />
          {busy === "save" ? "saving…" : "save options"}
        </button>
        <button
          class="ico-btn"
          type="button"
          disabled={busy !== "" || runBusy}
          onClick={runDlss}
        >
          <Icon glyph={Ico.play} />
          {busy === "run" ? "running dlss…" : "run dlss"}
        </button>
      </div>
      <ErrorText error={error} />
      {saveNote ? <p class="muted">{saveNote}</p> : null}
    </Card>
  );
}

/** Watermark burn-in settings (burned by the finalize step, before the re-mux). */
function WatermarkTab(props: {
  status: SeasonStatus;
  reload: () => void;
  liveRun: RunStatus | null;
  setLiveRun: (r: RunStatus | null) => void;
}) {
  const s = props.status;
  const [cfg, setCfg] = useState<SeasonConfig | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [saveNote, setSaveNote] = useState("");
  const [imgInfo, setImgInfo] = useState<{ ok: boolean; text: string } | null>(null);
  const runBusy = Boolean(props.liveRun && !isTerminal(props.liveRun));

  useEffect(() => {
    api
      .getSeasonConfig(s.account, s.season)
      .then(setCfg)
      .catch((err: Error) => setError(err.message));
  }, [s.account, s.season]);

  function set<K extends keyof SeasonConfig>(key: K, value: SeasonConfig[K]) {
    setCfg((prev) => (prev ? { ...prev, [key]: value } : prev));
  }

  /** Decode the picked file and report its pixel size + file size, flagging
   *  images with no transparent pixels — the burn overlays the render, so an
   *  opaque rectangle looks wrong. Samples evenly across the image for the
   *  alpha check (an entirely-opaque image has no transparent pixel anyway). */
  async function inspectImage(file: File) {
    const size =
      file.size < 1024
        ? `${file.size} B`
        : file.size < 1024 * 1024
          ? `${(file.size / 1024).toFixed(1)} kB`
          : `${(file.size / (1024 * 1024)).toFixed(2)} MB`;
    const url = URL.createObjectURL(file);
    try {
      const img = new Image();
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error("could not decode image"));
        img.src = url;
      });
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const ctx = canvas.getContext("2d");
      let hasAlpha = false;
      if (ctx) {
        ctx.drawImage(img, 0, 0);
        const { data: px } = ctx.getImageData(0, 0, canvas.width, canvas.height);
        // step through pixels (~64k samples max) looking for any transparency
        const step = Math.max(4, Math.floor(px.length / 4 / 65536)) * 4;
        for (let i = 3; i < px.length; i += step) {
          if (px[i] < 250) {
            hasAlpha = true;
            break;
          }
        }
      }
      setImgInfo({
        ok: hasAlpha,
        text: hasAlpha
          ? `${img.naturalWidth}×${img.naturalHeight} · ${size} · alpha channel present`
          : `${img.naturalWidth}×${img.naturalHeight} · ${size} · no alpha channel — the mark will be burned as an opaque rectangle; use a transparent PNG/WebP for a clean overlay`,
      });
    } catch {
      setImgInfo(null);
    } finally {
      // the decode-error path must release the blob URL too
      URL.revokeObjectURL(url);
    }
  }

  /** Upload the image (field "watermark"); the server stores it under a fixed
   *  name and returns a root-relative path, which we trim to the season-relative
   *  artifact path (relative to the season base dir) that the config stores. */
  async function uploadImage(file: File) {
    setBusy("upload");
    setError("");
    setImgInfo(null);
    try {
      const rel = await api.uploadFile(s.account, s.season, "watermark", file);
      // "<account>/<season>/image/watermark.<ext>" -> "image/watermark.<ext>"
      const idx = rel.indexOf("/image/");
      set("watermark_image", idx >= 0 ? rel.slice(idx + 1) : rel);
      void inspectImage(file);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  /** Only the watermark keys this tab owns: a full-object PUT would clobber
   *  newer server-side values with this stale snapshot. */
  async function save() {
    if (!cfg) return;
    setBusy("save");
    setError("");
    setSaveNote("");
    try {
      const res = await api.putSeasonConfig(s.account, s.season, {
        watermark_enabled: cfg.watermark_enabled,
        watermark_image: cfg.watermark_image,
        watermark_position: cfg.watermark_position,
        watermark_scale: cfg.watermark_scale,
        watermark_opacity: cfg.watermark_opacity,
        watermark_padding: cfg.watermark_padding,
      });
      setSaveNote(res.message);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  if (!cfg) {
    return error ? <ErrorText error={error} /> : <p class="muted">loading…</p>;
  }

  const previewPath = cfg.watermark_image;

  return (
    <Card title="watermark" icon={<Icon glyph={Ico.water} />}>
      <CheckField
        label="burn a watermark into the renders"
        checked={cfg.watermark_enabled}
        onChange={(v) => set("watermark_enabled", v)}
        title="when on, the finalize step overlays the image onto each raw render before the re-mux"
      />
      <div class="field">
        <label>image</label>
        <input
          type="file"
          accept=".jpg,.jpeg,.png,.webp"
          disabled={busy !== ""}
          onChange={(e) => {
            const f = (e.target as HTMLInputElement).files?.[0];
            if (f) void uploadImage(f);
          }}
        />
        {imgInfo ? (
          <p class={imgInfo.ok ? "muted" : "warn-text"}>{imgInfo.text}</p>
        ) : null}
        {cfg.watermark_image ? (
          <p class="muted">current: {cfg.watermark_image}</p>
        ) : null}
      </div>
      {previewPath ? <WatermarkPreview status={s} config={cfg} /> : null}
      <section class="dlss-section">
        <h3>placement</h3>
        <div class="field">
          <label>position</label>
          <select
            value={cfg.watermark_position || "bottom/right"}
            onChange={(e) => set("watermark_position", (e.target as HTMLSelectElement).value)}
          >
            {WATERMARK_POSITIONS.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </div>
        <RangeField
          label={`scale ${(cfg.watermark_scale ?? 0.1).toFixed(2)}`}
          title="fraction of the render width the watermark occupies"
          value={String(cfg.watermark_scale ?? 0.1)}
          min={0.02}
          max={1}
          step={0.01}
          onInput={(v) => set("watermark_scale", Number(v))}
        />
        <RangeField
          label={`opacity ${(cfg.watermark_opacity ?? 0.5).toFixed(2)}`}
          title="0 = invisible, 1 = fully opaque"
          value={String(cfg.watermark_opacity ?? 0.5)}
          min={0}
          max={1}
          step={0.05}
          onInput={(v) => set("watermark_opacity", Number(v))}
        />
        <RangeField
          label={`padding ${(cfg.watermark_padding ?? 0).toFixed(2)}`}
          title="inset from the anchored frame edge(s)"
          value={String(cfg.watermark_padding ?? 0)}
          min={0}
          max={0.2}
          step={0.01}
          onInput={(v) => set("watermark_padding", Number(v))}
        />
      </section>
      <p class="muted">
        burned by the finalize step before the re-mux; the provider original is
        preserved as <code>&lt;name&gt;.provider.mp4</code> and every run re-burns
        from it, so changing these options and re-running never double-burns.
      </p>
      <div class="row" style={{ marginTop: "12px" }}>
        <button
          class="accent ico-btn"
          type="button"
          disabled={busy !== "" || runBusy}
          onClick={save}
        >
          <Icon glyph={Ico.check} />
          {busy === "save" ? "saving…" : "save options"}
        </button>
      </div>
      <ErrorText error={error} />
      {saveNote ? <p class="muted">{saveNote}</p> : null}
    </Card>
  );
}

/** 1:1 scale preview: a frame at the season's aspect ratio with the image
 *  placed exactly where the finalize burn will put it (width = scale ×
 *  frame width, anchored position, padding insetting from the frame edges),
 *  so the sliders show the real on-frame proportions. */
function WatermarkPreview(props: { status: SeasonStatus; config: SeasonConfig }) {
  const s = props.status;
  const cfg = props.config;
  const [src, setSrc] = useState("");

  useEffect(() => {
    let objectUrl = "";
    let cancelled = false;
    api
      .fetchArtifactBlobUrl(s.account, s.season, cfg.watermark_image)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch(() => setSrc(""));
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [s.account, s.season, cfg.watermark_image]);

  const [aw, ah] = (cfg.aspect_ratio || "9:16").split(":").map(Number);
  const frameW = Number.isFinite(aw) && aw > 0 ? aw : 9;
  const frameH = Number.isFinite(ah) && ah > 0 ? ah : 16;

  const pos = cfg.watermark_position || "bottom/right";
  const scale = cfg.watermark_scale ?? 0.1;
  const pad = cfg.watermark_padding ?? 0;
  const opacity = cfg.watermark_opacity ?? 0.5;
  // mirror the burn placement: the mark keeps its natural aspect; a centered
  // axis anchors at 50% and translate(-50%) pulls it back over the middle
  const centeredX = pos === "center" || pos.split("/")[1] === "center";
  const centeredY = pos === "center";
  const anchored = pos !== "random";
  const style: CSSProperties = { width: `${scale * 100}%`, position: "absolute" };
  if (anchored) {
    const side = pos.split("/")[1];
    if (side === "left") style.left = `${pad * 100}%`;
    else if (side === "right") style.right = `${pad * 100}%`;
    else style.left = "50%";
    if (centeredY) style.top = "50%";
    else if (pos.startsWith("top")) style.top = `${pad * 100}%`;
    else style.bottom = `${pad * 100}%`;
    if (centeredX || centeredY)
      style.transform = `translate(${centeredX ? "-50%" : "0"}, ${centeredY ? "-50%" : "0"})`;
  } else {
    style.left = "25%";
    style.top = "25%";
  }

  if (!src) return null;
  return (
    <section class="dlss-section">
      <h3>preview</h3>
      <div
        class="wm-frame"
        style={{ aspectRatio: `${frameW} / ${frameH}`, opacity: String(opacity) }}
      >
        <img src={src} alt={cfg.watermark_image} style={style} />
      </div>
    </section>
  );
}

function RunsTab(props: { status: SeasonStatus }) {
  const runs = props.status.runs;
  const [logFor, setLogFor] = useState<string>("");
  return (
    <Card title="run history" icon={<Icon glyph={Ico.history} />}>
      {runs.length === 0 ? (
        <p class="muted">no runs for this season yet.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>id</th>
              <th>workflow</th>
              <th>state</th>
              <th>started</th>
              <th>finished</th>
              <th>error</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id}>
                <td class="mono">{r.id}</td>
                <td>{r.workflow}</td>
                <td>
                  <Badge state={r.status} />
                </td>
                <td>{r.started_at}</td>
                <td>{r.finished_at}</td>
                <td>{r.error}</td>
                <td>
                  {r.log_exists ? (
                    <button
                      class="ico-btn"
                      style={{ padding: "3px 10px", fontSize: "12px" }}
                      onClick={() => setLogFor(r.id)}
                    >
                      <Icon glyph={Ico.clipboard} />
                      log
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {logFor ? <RunLogModal runId={logFor} onClose={() => setLogFor("")} /> : null}
    </Card>
  );
}

/** Per-run log tail viewer (PLAN-UI phase 7). */
function RunLogModal(props: { runId: string; onClose: () => void }) {
  const [log, setLog] = useState<{ text: string; truncated: boolean } | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let cancelled = false;
    api
      .runLog(props.runId)
      .then((l) => {
        if (!cancelled) setLog({ text: l.text, truncated: l.truncated });
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [props.runId]);
  return (
    <div class="textpanel" style={{ marginTop: "12px" }}>
      <div class="row" style={{ justifyContent: "space-between", marginBottom: "8px" }}>
        <strong class="mono">{props.runId}</strong>
        <button
          class="ico-btn"
          style={{ padding: "3px 10px", fontSize: "12px" }}
          onClick={props.onClose}
        >
          <Icon glyph={Ico.close} />
          close
        </button>
      </div>
      {error ? <ErrorText error={error} /> : null}
      {!log && !error ? <p class="muted">loading log…</p> : null}
      {log ? (
        <>
          {log.truncated ? <p class="muted">showing the tail of a larger log.</p> : null}
          <div class="textpanel mono">{log.text || "(empty log)"}</div>
        </>
      ) : null}
    </div>
  );
}
const IMAGE_EXT = /\.(png|jpe?g|webp)$/i;
const AUDIO_EXT = /\.(mp3|wav|ogg|m4a|flac)$/i;
const TEXT_EXT = /\.(json|txt|log)$/i;

function ArtifactsTab(props: { status: SeasonStatus }) {
  const s = props.status;
  const [files, setFiles] = useState<ArtifactFile[] | null>(null);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState("");

  useEffect(() => {
    setFiles(null);
    setSelected("");
    api
      .listArtifacts(s.account, s.season)
      .then(setFiles)
      .catch((err: Error) => setError(err.message));
  }, [s.account, s.season]);

  if (error) return <ErrorText error={error} />;
  if (!files) return <p class="muted">loading artifacts…</p>;

  // group by top-level season directory: matches the pipeline steps
  const sections = new Map<string, ArtifactFile[]>();
  for (const file of files) {
    const section = file.path.split("/")[0] || "root";
    const list = sections.get(section) ?? [];
    list.push(file);
    sections.set(section, list);
  }

  return (
    <>
      {[...sections.entries()].map(([section, list]) => (
        <Card key={section} title={`artifacts: ${section}`}>
          <div class="grid">
            {list
              .filter((f) => IMAGE_EXT.test(f.path))
              .map((f) => (
                <button
                  key={f.path}
                  class={f.path === selected ? "pressed" : ""}
                  onClick={() => setSelected(f.path)}
                  title={f.path}
                >
                  <ArtifactImage account={s.account} season={s.season} path={f.path} />
                  <div class="muted">
                    <Icon glyph={iconForPath(f.path)} /> {f.path.split("/").pop()}
                  </div>
                </button>
              ))}
          </div>
          <h3 style={{ marginTop: "14px" }}>files</h3>
          <ul class="navlist" aria-label={`${section} files`}>
            {list.map((f) => (
              <li key={f.path}>
                <button
                  type="button"
                  class={`navlist-item ${f.path === selected ? "active" : ""}`.trim()}
                  aria-pressed={f.path === selected}
                  onClick={() => setSelected(f.path)}
                  title={f.path}
                >
                  <span class="name">
                    <Icon glyph={iconForPath(f.path)} /> {f.path.split("/").pop()}
                  </span>
                  <span class="meta">{Math.round(f.size / 1024)} KB</span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
      ))}
      {selected ? (
        <Card title="viewer" icon={<Icon glyph={Ico.eye} />}>
          <ArtifactViewer account={s.account} season={s.season} path={selected} />
        </Card>
      ) : null}
    </>
  );
}

function ArtifactViewer(props: { account: string; season: string; path: string }) {
  const [text, setText] = useState("");
  const [src, setSrc] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    setText("");
    setSrc("");
    setError("");
    if (TEXT_EXT.test(props.path)) {
      // stale-response guard like the blob branch below: a fast switch
      // between two text artifacts must not paint the older fetch later
      let cancelled = false;
      api
        .artifactText(props.account, props.season, props.path)
        .then((t) => {
          if (cancelled) return;
          try {
            setText(JSON.stringify(JSON.parse(t), null, 2));
          } catch {
            setText(t);
          }
        })
        .catch((err: Error) => {
          if (!cancelled) setError(err.message);
        });
      return () => {
        cancelled = true;
      };
    }
    let objectUrl = "";
    let cancelled = false;
    api
      .fetchArtifactBlobUrl(props.account, props.season, props.path)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [props.account, props.season, props.path]);

  if (error) return <ErrorText error={error} />;
  if (TEXT_EXT.test(props.path)) {
    return text ? (
      <div class="textpanel mono">{text}</div>
    ) : (
      <p class="muted">loading…</p>
    );
  }
  if (AUDIO_EXT.test(props.path)) {
    return src ? (
      <audio key={src} controls src={src} style={{ width: "100%" }} />
    ) : (
      <p class="muted">loading…</p>
    );
  }
  if (IMAGE_EXT.test(props.path)) {
    return src ? (
      <img key={src} src={src} alt={props.path} style={{ maxWidth: "100%", borderRadius: "10px" }} />
    ) : (
      <p class="muted">loading…</p>
    );
  }
  return <p class="muted">no viewer for this file type (download from the server instead).</p>;
}

function ArtifactImage(props: { account: string; season: string; path: string }) {
  const [src, setSrc] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let objectUrl = "";
    let cancelled = false;
    api
      .fetchArtifactBlobUrl(props.account, props.season, props.path)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrl = url;
        setSrc(url);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [props.account, props.season, props.path]);

  if (error) return <span class="muted">{error}</span>;
  if (!src) return <span class="muted">…</span>;
  return <img src={src} alt={props.path} style={{ maxWidth: "100%", borderRadius: "8px" }} />;
}
