import { signal } from "@preact/signals";
import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import {
  api,
  pollRun,
  type RunStatus,
  type SeasonStatus,
  type Workflow,
} from "../api";
import { Badge, Card, CheckField, ErrorText, TextField } from "../components";

type Tab = "workspace" | "episodes" | "videos" | "runs";

export function SeasonView(props: { account: string; season: string }) {
  const [tab, setTab] = useState<Tab>("workspace");
  const status = signal<SeasonStatus | null>(null);
  const statusError = signal("");
  const seq = useRef(0);

  const reload = useCallback(() => {
    const my = ++seq.current; // drops late responses when switching accounts
    api
      .seasonStatus(props.account, props.season)
      .then((s) => {
        if (seq.current !== my) return;
        status.value = s;
        statusError.value = "";
      })
      .catch((err: Error) => {
        if (seq.current !== my) return;
        statusError.value = err.message;
      });
  }, [props.account, props.season]);

  useEffect(() => {
    status.value = null;
    statusError.value = "";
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
        {(["workspace", "episodes", "videos", "runs"] as Tab[]).map((t) => (
          <button class={t === tab ? "active" : ""} onClick={() => setTab(t)}>
            {t}
          </button>
        ))}
      </div>
      {tab === "workspace" ? <WorkspaceTab status={s} reload={reload} /> : null}
      {tab === "episodes" ? <EpisodesTab status={s} reload={reload} /> : null}
      {tab === "videos" ? <VideosTab status={s} /> : null}
      {tab === "runs" ? <RunsTab status={s} /> : null}
    </>
  );
}

function WorkspaceTab(props: { status: SeasonStatus; reload: () => void }) {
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
              <button key={w} disabled={Boolean(busy)} onClick={() => run(w)}>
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
    </>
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

  const loadSeq = useRef(0);

  const load = useCallback(
    (episode: string) => {
      const seq = ++loadSeq.current; // drops late responses when switching episodes fast
      setPromptText("");
      setCaptionText("");
      setRequestText("");
      setShowRequest(false);
      setError("");
      if (!episode) return;
      api
        .promptText(s.account, s.season, episode)
        .then((t) => {
          if (loadSeq.current === seq) setPromptText(t);
        })
        .catch(() => {
          if (loadSeq.current === seq) setPromptText("(no prompt file)");
        });
      api
        .captionText(s.account, s.season, episode)
        .then((t) => {
          if (loadSeq.current === seq) setCaptionText(t);
        })
        .catch(() => {
          if (loadSeq.current === seq) setCaptionText("(no caption file)");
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
              <h3>prompt</h3>
              <div class="textpanel mono">{promptText}</div>
              <h3 style={{ marginTop: "14px" }}>caption</h3>
              <div class="textpanel mono">{captionText}</div>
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
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}