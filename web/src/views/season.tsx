import { useSignal } from "@preact/signals";
import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import {
  api,
  type ArtifactFile,
  pollRun,
  type RunStatus,
  type SeasonConfig,
  type SeasonStatus,
  type Workflow,
} from "../api";
import { Badge, Card, CheckField, ErrorText, TextField, TypedConfirm } from "../components";
import { openProjects } from "../store";

type Tab = "workspace" | "episodes" | "videos" | "runs" | "artifacts";

export function SeasonView(props: { account: string; season: string }) {
  const [tab, setTab] = useState<Tab>("workspace");
  // useSignal (not signal()): memoized per component instance, so the
  // callback deps below stay stable and writes trigger subscribed re-renders
  const status = useSignal<SeasonStatus | null>(null);
  const statusError = useSignal("");
  const seqRef = useRef(0);

  const reload = useCallback(() => {
    const my = ++seqRef.current; // drops late responses when switching accounts
    api
      .seasonStatus(props.account, props.season)
      .then((s) => {
        if (seqRef.current !== my) return;
        status.value = s;
        statusError.value = "";
      })
      .catch((err: Error) => {
        if (seqRef.current !== my) return;
        statusError.value = err.message;
      });
  }, [props.account, props.season, status, statusError]);

  // App keys this view by account/season, so switching always remounts with
  // fresh signals; the effect only needs to load.
  useEffect(() => {
    reload();
  }, [reload]);

  const s = status.value;

  if (statusError.value && !s) {
    return <Card><ErrorText error={statusError.value} /><button onClick={reload}>retry</button></Card>;
  }
  if (!s) return <p class="muted">loading season…</p>;

  return (
    <>
      <div class="tabs">
        {(["workspace", "episodes", "videos", "runs", "artifacts"] as Tab[]).map((t) => (
          <button class={t === tab ? "active" : ""} onClick={() => setTab(t)}>
            {t}
          </button>
        ))}
      </div>
      {tab === "workspace" ? (
        <WorkspaceTab status={s} reload={reload} onReview={() => setTab("episodes")} />
      ) : null}
      {tab === "episodes" ? <EpisodesTab status={s} reload={reload} /> : null}
      {tab === "videos" ? <VideosTab status={s} /> : null}
      {tab === "runs" ? <RunsTab status={s} /> : null}
      {tab === "artifacts" ? <ArtifactsTab status={s} /> : null}
    </>
  );
}

function WorkspaceTab(props: {
  status: SeasonStatus;
  reload: () => void;
  onReview: () => void;
}) {
  const s = props.status;
  const [force, setForce] = useState(false);
  const [preview, setPreview] = useState(false);
  const [noCompress, setNoCompress] = useState(false);
  const [device, setDevice] = useState("");
  const [align, setAlign] = useState(false);
  const [episodes, setEpisodes] = useState("");
  const [busy, setBusy] = useState<string>("");
  const [error, setError] = useState("");
  const [activeRun, setActiveRun] = useState<RunStatus | null>(null);

  async function run(workflow: Workflow) {
    setBusy(workflow);
    setError("");
    try {
      const run0 = await api.startRun(s.account, s.season, {
        workflow,
        force,
        preview,
        no_compress: noCompress,
        device,
        align,
        episodes,
      });
      setActiveRun(run0);
      const final = await pollRun(run0.id, (r) => setActiveRun({ ...r }));
      if (final.status === "succeeded") props.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy("");
      props.reload();
    }
  }

  return (
    <>
      <Card title="artifacts">
        <div class="row">
          <Badge state={s.config_exists ? "config" : "no config"} ok={s.config_exists} />
          <Badge state={s.analysis_exists ? "analysis" : "no analysis"} ok={s.analysis_exists} />
          <Badge
            state={s.image_analysis.character || s.image_analysis.style ? "image analysis" : "no image analysis"}
            ok={Boolean(s.image_analysis.character || s.image_analysis.style)}
          />
          <Badge state={s.prompts_exist ? "prompts" : "no prompts"} ok={s.prompts_exist} />
          <Badge state={s.captions_exist ? "captions" : "no captions"} ok={s.captions_exist} />
          <Badge state={`${s.videos.length} videos`} ok={s.videos.length > 0} />
        </div>
      </Card>
      <Card title="run workflows">
        <div class="field-row">
          <TextField
            label="episodes filter (video)"
            placeholder="e01,e02"
            value={episodes}
            onInput={setEpisodes}
          />
          <TextField
            label="asr device"
            placeholder="cpu / cuda"
            value={device}
            onInput={setDevice}
          />
        </div>
        <div class="row">
          <CheckField label="force" checked={force} onChange={setForce} />
          <CheckField label="preview (video)" checked={preview} onChange={setPreview} />
          <CheckField label="no compress (video)" checked={noCompress} onChange={setNoCompress} />
          <CheckField label="align (asr)" checked={align} onChange={setAlign} />
        </div>
        <div class="row" style={{ marginTop: "12px" }}>
          {(["audio", "asr", "image", "prompts", "caption", "video"] as Workflow[]).map(
            (w) => (
              <button key={w} class="accent" disabled={Boolean(busy)} onClick={() => run(w)}>
                {busy === w ? `${w}…` : `run ${w}`}
              </button>
            )
          )}
        </div>
        <ErrorText error={error} />
        {activeRun ? (
          <p class="muted">
            run {activeRun.id}: <Badge state={activeRun.status} /> {activeRun.error}
          </p>
        ) : null}
      </Card>
      <PipelineCard status={s} reload={props.reload} onReview={props.onReview} />
      <ConfigCard account={s.account} season={s.season} />
      <CopyExportCard account={s.account} season={s.season} reload={props.reload} />
      <DeleteSeasonCard account={s.account} season={s.season} />
    </>
  );
}

/** Season duplication + prompt/caption zip export (PLAN-UI phase 7). */
function CopyExportCard(props: { account: string; season: string; reload: () => void }) {
  const [target, setTarget] = useState("");
  const [copyAudio, setCopyAudio] = useState(false);
  const [copyVideo, setCopyVideo] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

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
    <Card title="copy / export">
      <form onSubmit={copy}>
        <div class="field-row">
          <TextField label={`copy ${props.account}/${props.season} to season id`} value={target} onInput={setTarget} placeholder="s02" />
        </div>
        <div class="row">
          <CheckField label="copy audio (song + analysis)" checked={copyAudio} onChange={setCopyAudio} />
          <CheckField label="copy videos" checked={copyVideo} onChange={setCopyVideo} />
          <button class="accent" type="submit" disabled={busy || !target}>
            {busy ? "copying…" : "copy season"}
          </button>
          <a href={api.exportUrl(props.account, props.season)} download>
            <button type="button">export prompts zip</button>
          </a>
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
    <Card title="danger zone">
      {!confirming ? (
        <button class="danger" onClick={() => setConfirming(true)}>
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

const PIPELINE_STEPS: Workflow[] = ["audio", "asr", "image", "prompts", "caption", "video"];

/** Step completion derived from the season status (PLAN-UI phase 5). */
function stepDone(s: SeasonStatus, step: Workflow): boolean {
  switch (step) {
    case "audio":
      return s.analysis_exists;
    case "asr":
      return s.asr_exists;
    case "image":
      return Boolean(s.image_analysis.character || s.image_analysis.style);
    case "prompts":
      return s.prompts_exist;
    case "caption":
      return s.captions_exist;
    case "video":
      return (
        s.episodes.length > 0 &&
        s.episodes.every((ep) => {
          const v = (ep.video ?? {}) as Record<string, unknown>;
          return v.status === "completed";
        })
      );
  }
}

function PipelineCard(props: {
  status: SeasonStatus;
  reload: () => void;
  onReview: () => void;
}) {
  const s = props.status;
  const [includeAsr, setIncludeAsr] = useState(true);
  const [pauseBeforeVideo, setPauseBeforeVideo] = useState(true);
  const [running, setRunning] = useState(false);
  const [current, setCurrent] = useState<Workflow | "">("");
  const [failed, setFailed] = useState("");
  const [awaitingReview, setAwaitingReview] = useState(false);

  async function runSteps(steps: Workflow[]) {
    setFailed("");
    for (const step of steps) {
      setCurrent(step);
      try {
        const run0 = await api.startRun(s.account, s.season, { workflow: step });
        const final = await pollRun(run0.id, undefined, 2000);
        props.reload();
        if (final.status !== "succeeded") {
          setFailed(`${step}: ${final.error || final.status}`);
          return;
        }
      } catch (err) {
        setFailed(`${step}: ${(err as Error).message}`);
        return;
      }
    }
    setCurrent("");
  }

  async function runPipeline() {
    setRunning(true);
    setAwaitingReview(false);
    const steps = PIPELINE_STEPS.filter((w) => w !== "asr" || includeAsr);
    const preVideo = steps.filter((w) => w !== "video");
    await runSteps(preVideo);
    if (!failed && steps.includes("video") && pauseBeforeVideo) {
      setAwaitingReview(true); // gate: review prompts before burning provider credits
    } else if (!failed) {
      await runSteps(["video"]);
    }
    setRunning(false);
  }

  async function runVideoStep() {
    setRunning(true);
    setAwaitingReview(false);
    await runSteps(["video"]);
    setRunning(false);
  }

  return (
    <Card title="pipeline">
      <div class="row">
        {PIPELINE_STEPS.map((step) => {
          const isCurrent = current === step;
          const isFailed = failed.startsWith(`${step}:`);
          return (
            <span key={step} class="row" style={{ gap: "5px" }}>
              <Badge
                state={isCurrent ? "running" : isFailed ? "failed" : stepDone(s, step) ? "done" : "pending"}
                ok={isCurrent ? undefined : isFailed ? false : stepDone(s, step)}
              />
              <span class="muted">{step}</span>
            </span>
          );
        })}
      </div>
      <div class="row" style={{ marginTop: "12px" }}>
        <CheckField label="include asr" checked={includeAsr} onChange={setIncludeAsr} />
        <CheckField
          label="pause before video (review prompts)"
          checked={pauseBeforeVideo}
          onChange={setPauseBeforeVideo}
        />
        <button class="accent" disabled={running} onClick={runPipeline}>
          {running && !awaitingReview ? "running pipeline…" : "run pipeline"}
        </button>
      </div>
      <p class="muted">
        Chain: audio → asr → image → prompts → caption → video. Completed steps are skipped
        fast; a failed step stops the chain (fix, then run pipeline again to resume).
      </p>
      <ErrorText error={failed} />
      {awaitingReview ? (
        <div class="row" style={{ marginTop: "8px" }}>
          <button onClick={props.onReview}>review prompts / captions</button>
          <button class="accent" onClick={runVideoStep}>prompts look good — run video</button>
        </div>
      ) : null}
    </Card>
  );
}

function ConfigCard(props: { account: string; season: string }) {
  const [config, setConfig] = useState<SeasonConfig | null>(null);
  const [lastSaved, setLastSaved] = useState<SeasonConfig | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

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

  // prompt-affecting fields moved since the last save in this session:
  // existing prompts/captions/video may not match the new plan
  const stale =
    lastSaved !== null &&
    (lastSaved.episode_count !== config.episode_count ||
      lastSaved.episode_duration !== config.episode_duration ||
      lastSaved.theme !== config.theme);

  async function save(e: Event) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await api.putSeasonConfig(props.account, props.season, {
        ...(config as SeasonConfig),
      });
      setMessage(res.message);
      setLastSaved({ ...(config as SeasonConfig) });
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="season config">
      <form onSubmit={save}>
        <div class="field-row">
          <TextField
            label="episodes"
            value={String(config.episode_count)}
            onInput={(v) => set("episode_count", Number(v) || 0)}
          />
          <TextField
            label="episode duration (s)"
            value={String(config.episode_duration)}
            onInput={(v) => set("episode_duration", Number(v) || 0)}
          />
          <TextField label="provider" value={config.provider} onInput={(v) => set("provider", v)} />
          <TextField
            label="provider model"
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
          <TextField label="theme hint" value={config.theme} onInput={(v) => set("theme", v)} />
        </div>
        <p class="muted">
          song: {config.song_file || "(none)"}
        </p>
        {stale ? (
          <p class="muted">
            episode count/duration/theme changed since last save - regenerate prompts and
            captions before running video.
          </p>
        ) : null}
        <div class="row">
          <button class="accent" type="submit" disabled={busy}>
            {busy ? "saving…" : "save config"}
          </button>
        </div>
        <ErrorText error={error} />
        {message ? <p class="muted">{message}</p> : null}
      </form>
    </Card>
  );
}

function EpisodesTab(props: { status: SeasonStatus; reload: () => void }) {
  const s = props.status;
  const [selected, setSelected] = useState<string>("");
  const [promptText, setPromptText] = useState("");
  const [captionText, setCaptionText] = useState("");
  const [requestText, setRequestText] = useState("");
  const [showRequest, setShowRequest] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  // edit mode for prompts/captions (PLAN-UI phase 3)
  const [editing, setEditing] = useState<"" | "prompt" | "caption">("");
  const [draft, setDraft] = useState("");

  const loadSeqRef = useRef(0);

  const load = useCallback(
    (episode: string) => {
      const seq = ++loadSeqRef.current; // drops late responses when switching episodes fast
      setPromptText("");
      setCaptionText("");
      setRequestText("");
      setShowRequest(false);
      setError("");
      setEditing("");
      setDraft("");
      if (!episode) return;
      api
        .promptText(s.account, s.season, episode)
        .then((t) => {
          if (loadSeqRef.current === seq) setPromptText(t);
        })
        .catch(() => {
          if (loadSeqRef.current === seq) setPromptText("(no prompt file)");
        });
      api
        .captionText(s.account, s.season, episode)
        .then((t) => {
          if (loadSeqRef.current === seq) setCaptionText(t);
        })
        .catch(() => {
          if (loadSeqRef.current === seq) setCaptionText("(no caption file)");
        });
    },
    [s.account, s.season]
  );

  function toggleRequest() {
    if (showRequest) {
      setShowRequest(false);
      return;
    }
    api
      .requestJson(s.account, s.season, selected)
      .then((text) => {
        setRequestText(text);
        setShowRequest(true);
      })
      .catch((err: Error) => {
        setRequestText(`(no captured request: ${err.message})`);
        setShowRequest(true);
      });
  }

  /** Pretty-print captured wire-request JSON; fall back to raw text. */
  function formatRequest(): string {
    try {
      return JSON.stringify(JSON.parse(requestText), null, 2);
    } catch {
      return requestText;
    }
  }

  async function regenerate(kind: "prompts" | "caption") {
    setBusy(kind);
    setError("");
    try {
      const run0 = await api.startRun(s.account, s.season, { workflow: kind, force: true });
      await pollRun(run0.id, undefined, 1500);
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

  /** A wire request exists when the manifest entry carries wire_request. */
  function hasRequest(episode: string): boolean {
    const ep = s.episodes.find((item) => item.id === episode);
    const v = (ep?.video ?? {}) as Record<string, unknown>;
    return Boolean(v.wire_request);
  }

  return (
    <Card title="episodes">
      {s.episodes.length === 0 ? (
        <p class="muted">no analysis yet — run “audio” in the workspace tab.</p>
      ) : (
        <>
          <div class="row">
            {s.episodes.map((ep) => (
              <button
                key={ep.id}
                class={ep.id === selected ? "pressed" : ""}
                onClick={() => {
                  setSelected(ep.id);
                  load(ep.id);
                }}
              >
                {ep.id} ({ep.start.toFixed(0)}–{ep.end.toFixed(0)}s)
              </button>
            ))}
          </div>
          {selected ? (
            <>
              <div class="row" style={{ margin: "12px 0" }}>
                <button disabled={Boolean(busy)} onClick={() => regenerate("prompts")}>
                  {busy === "prompts" ? "regenerating…" : "regenerate prompt"}
                </button>
                <button disabled={Boolean(busy)} onClick={() => regenerate("caption")}>
                  {busy === "caption" ? "regenerating…" : "regenerate caption"}
                </button>
                {hasRequest(selected) ? (
                  <button onClick={toggleRequest}>
                    {showRequest ? "hide provider request" : "provider request sent"}
                  </button>
                ) : null}
              </div>
              {showRequest ? (
                <>
                  <h3>provider request (exact payload sent)</h3>
                  <div class="textpanel mono">{formatRequest()}</div>
                </>
              ) : null}
              <div class="row" style={{ marginTop: "14px" }}>
                <h3 style={{ margin: 0 }}>prompt</h3>
                {editing === "prompt" ? (
                  <>
                    {draft !== promptText ? <span class="muted">• unsaved changes</span> : null}
                    <button class="accent" disabled={Boolean(busy)} onClick={saveEdit}>
                      {busy === "save" ? "saving…" : "save"}
                    </button>
                    <button onClick={() => startEdit("prompt")} title="reset to saved text">
                      reset
                    </button>
                    <button onClick={() => setEditing("")}>cancel</button>
                  </>
                ) : (
                  <button onClick={() => startEdit("prompt")}>edit</button>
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
                <div class="textpanel mono">{promptText}</div>
              )}
              <div class="row" style={{ marginTop: "14px" }}>
                <h3 style={{ margin: 0 }}>caption</h3>
                {editing === "caption" ? (
                  <>
                    {draft !== captionText ? <span class="muted">• unsaved changes</span> : null}
                    <button class="accent" disabled={Boolean(busy)} onClick={saveEdit}>
                      {busy === "save" ? "saving…" : "save"}
                    </button>
                    <button onClick={() => startEdit("caption")} title="reset to saved text">
                      reset
                    </button>
                    <button onClick={() => setEditing("")}>cancel</button>
                  </>
                ) : (
                  <button onClick={() => startEdit("caption")}>edit</button>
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
            </>
          ) : (
            <p class="muted">select an episode.</p>
          )}
          <ErrorText error={error} />
        </>
      )}
    </Card>
  );
}

function VideosTab(props: { status: SeasonStatus }) {
  const s = props.status;
  const [playing, setPlaying] = useState("");
  const [videoSrc, setVideoSrc] = useState("");
  const [videoError, setVideoError] = useState("");

  // blob-fetch so playback works under bearer auth (a <video src> can't send headers)
  useEffect(() => {
    if (!playing) return;
    let objectUrl = "";
    let cancelled = false;
    setVideoSrc("");
    setVideoError("");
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
    };
  }, [playing, s.account, s.season]);

  return (
    <Card title="video gallery">
      {s.videos.length === 0 ? (
        <p class="muted">no videos yet — run “video” in the workspace tab.</p>
      ) : (
        <>
          <table>
            <thead>
              <tr>
                <th>episode</th>
                <th>video state</th>
                <th>request</th>
                <th>error</th>
              </tr>
            </thead>
            <tbody>
              {s.episodes.map((ep) => {
                const v = (ep.video ?? {}) as Record<string, unknown>;
                const compress = typeof v.compress === "string" ? v.compress : "";
                const status = typeof v.status === "string" ? v.status : "";
                const compressError = typeof v.compress_error === "string" ? v.compress_error : "";
                return (
                  <tr key={ep.id}>
                    <td>{ep.id}</td>
                    <td>
                      <Badge state={compress || status || "none"} />
                    </td>
                    <td class="mono">{typeof v.request_id === "string" ? v.request_id : ""}</td>
                    <td>{compressError || (typeof v.error === "string" ? v.error : "")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <h3 style={{ marginTop: "16px" }}>files</h3>
          <div class="row">
            {s.videos.map((v) => (
              <button
                key={v.name}
                class={v.name === playing ? "pressed" : ""}
                onClick={() => setPlaying(v.name)}
              >
                {v.name}
              </button>
            ))}
          </div>
          {playing ? (
            <div style={{ marginTop: "14px" }}>
              {videoError ? (
                <ErrorText error={videoError} />
              ) : videoSrc ? (
                <video key={videoSrc} controls src={videoSrc} />
              ) : (
                <p class="muted">loading video…</p>
              )}
            </div>
          ) : null}
        </>
      )}
    </Card>
  );
}

function RunsTab(props: { status: SeasonStatus }) {
  const runs = props.status.runs;
  const [logFor, setLogFor] = useState<string>("");
  return (
    <Card title="run history">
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
                    <button style={{ padding: "3px 10px", fontSize: "12px" }} onClick={() => setLogFor(r.id)}>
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
        <button style={{ padding: "3px 10px", fontSize: "12px" }} onClick={props.onClose}>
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
                  <div class="muted">{f.path.split("/").pop()}</div>
                </button>
              ))}
          </div>
          <h3 style={{ marginTop: "14px" }}>files</h3>
          <div class="row">
            {list.map((f) => (
              <button
                key={f.path}
                class={f.path === selected ? "pressed" : ""}
                onClick={() => setSelected(f.path)}
                title={f.path}
              >
                {f.path} ({Math.round(f.size / 1024)}kb)
              </button>
            ))}
          </div>
        </Card>
      ))}
      {selected ? (
        <Card title="viewer">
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
      api
        .artifactText(props.account, props.season, props.path)
        .then((t) => {
          try {
            setText(JSON.stringify(JSON.parse(t), null, 2));
          } catch {
            setText(t);
          }
        })
        .catch((err: Error) => setError(err.message));
      return;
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
