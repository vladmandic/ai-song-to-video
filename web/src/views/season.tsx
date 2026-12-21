import { useSignal } from "@preact/signals";
import { defaultStyles, JsonView } from "react-json-view-lite";
import { useCallback, useEffect, useRef, useState } from "preact/hooks";

import {
  api,
  type ArtifactFile,
  pollRun,
  type RunStatus,
  type SeasonConfig,
  type SeasonStatus,
  type SongInfo,
  type VideoInfo,
  type Workflow,
} from "../api";
import { Badge, Card, CheckField, ErrorText, TextField, TypedConfirm } from "../components";
import { openProjects } from "../store";

type Tab = "workspace" | "audio" | "asr" | "image" | "videos" | "runs" | "artifacts";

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

  const tabs: { id: Tab; label: string }[] = [
    { id: "workspace", label: "workspace" },
    { id: "audio", label: "audio" },
    { id: "asr", label: "asr" },
    { id: "image", label: "image" },
    { id: "videos", label: "videos" },
    { id: "runs", label: "history" },
    { id: "artifacts", label: "artifacts" },
  ];
  const doneSteps = PIPELINE_STEPS.filter((w) => stepDone(s, w)).length;

  return (
    <>
      <div class="season-head">
        <h2>
          {props.account} / {props.season}
        </h2>
        <span class="muted">
          {doneSteps}/{PIPELINE_STEPS.length} pipeline steps · {videosDone(s)}/{s.episodes.length} videos
          ready
        </span>
      </div>
      <div class="seg" role="tablist">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={t.id === tab}
            class={t.id === tab ? "active" : ""}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === "workspace" ? (
        <WorkspaceTab status={s} reload={reload} onReview={() => setTab("videos")} />
      ) : null}
      {tab === "audio" ? <AudioTab status={s} /> : null}
      {tab === "asr" ? <AsrTab status={s} /> : null}
      {tab === "image" ? <ImageTab status={s} /> : null}
      {tab === "videos" ? <VideosTab status={s} reload={reload} /> : null}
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
  const [refAudio, setRefAudio] = useState(false);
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
        ref_audio: refAudio,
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
      <PipelineCard status={s} reload={props.reload} onReview={props.onReview} />
      <Card title="run a single step">
        <div class="field-row">
          <TextField
            label="episodes filter (video)"
            placeholder="e01,e02"
            value={episodes}
            onInput={setEpisodes}
          />
        </div>
        <div class="row">
          <CheckField label="force" checked={force} onChange={setForce} />
          <CheckField label="preview (video)" checked={preview} onChange={setPreview} />
          <CheckField label="no compress (video)" checked={noCompress} onChange={setNoCompress} />
          <CheckField
            label="ref audio (video)"
            checked={refAudio}
            onChange={setRefAudio}
          />
          <CheckField label="align (asr)" checked={align} onChange={setAlign} />
        </div>
        <div class="row" style={{ marginTop: "12px" }}>
          {(["madmom", "audio", "asr", "image", "prompts", "caption", "video"] as Workflow[]).map(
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

const PIPELINE_STEPS: Workflow[] = [
  "madmom",
  "audio",
  "asr",
  "image",
  "prompts",
  "caption",
  "video",
];

/** mm:ss with one decimal, e.g. 0:07.3 / 2:03.4 */
function stamp(seconds: unknown): string {
  const value = typeof seconds === "number" ? seconds : Number(seconds) || 0;
  const m = Math.floor(value / 60);
  const rest = value - m * 60;
  return `${m}:${rest.toFixed(1).padStart(4, "0")}`;
}

/** Episodes whose video finished with status "completed". */
function videosDone(s: SeasonStatus): number {
  return s.episodes.filter((ep) => {
    const v = (ep.video ?? {}) as Record<string, unknown>;
    return v.status === "completed";
  }).length;
}

/** Step completion derived from the season status (PLAN-UI phase 5). */
function stepDone(s: SeasonStatus, step: Workflow): boolean {
  switch (step) {
    case "madmom":
      return s.madmom_exists;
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
  const [includeMadmom, setIncludeMadmom] = useState(true);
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
    const steps = PIPELINE_STEPS.filter(
      (w) => (w !== "madmom" || includeMadmom) && (w !== "asr" || includeAsr)
    );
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
      <ol class="stepper" aria-label="pipeline steps">
        {PIPELINE_STEPS.map((step) => {
          const isCurrent = current === step;
          const isFailed = failed.startsWith(`${step}:`);
          const done = stepDone(s, step);
          const cls = isCurrent ? "current" : isFailed ? "failed" : done ? "done" : "";
          return (
            <li
              key={step}
              class={`step ${cls}`.trim()}
              title={isCurrent ? "running" : isFailed ? "failed" : done ? "done" : "pending"}
            >
              <span class="step-node" aria-hidden="true" />
              <span class="step-name">{step}</span>
            </li>
          );
        })}
      </ol>
      <div class="row">
        <button class="accent big" disabled={running} onClick={runPipeline}>
          {running && !awaitingReview ? "running pipeline…" : "run pipeline"}
        </button>
        <CheckField label="include madmom" checked={includeMadmom} onChange={setIncludeMadmom} />
        <CheckField label="include asr" checked={includeAsr} onChange={setIncludeAsr} />
        <CheckField
          label="pause before video (review prompts)"
          checked={pauseBeforeVideo}
          onChange={setPauseBeforeVideo}
        />
      </div>
      <p class="muted">
        Chain: madmom → audio → asr → image → prompts → caption → video. Completed steps are
        skipped fast; a failed step stops the chain (fix, then run pipeline again to resume).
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
      lastSaved.ref_audio !== config.ref_audio ||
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
            label="duration (s)"
            value={String(config.episode_duration)}
            onInput={(v) => set("episode_duration", Number(v) || 0)}
          />
        </div>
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
        <div class="field-row">
          <TextField label="theme hint" value={config.theme} onInput={(v) => set("theme", v)} />
        </div>
        <div class="row" style={{ marginTop: "8px" }}>
          <CheckField
            label="ref audio (v7: send each episode's song segment as a reference audio)"
            checked={config.ref_audio}
            onChange={(v) => set("ref_audio", v)}
          />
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

  if (!s.analysis_exists) {
    return (
      <Card title="audio">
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
      <Card title="Analysis">
        {insights ? (
          <table>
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
                    <table>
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
      <Card title="loudness">
        {loudnorm ? (
          <table>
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
    <Card title="beat analysis">
      {props.exists && b ? (
        <table>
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
  if (props.error) return <Card title="info"><ErrorText error={props.error} /></Card>;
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
    <Card title="info">
      <table>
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
    <Card title="metadata">
      {tags && Object.keys(tags).length > 0 ? (
        <table>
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
        class="transport-play accent"
        onClick={props.onToggle}
        aria-label={props.playing ? "pause" : "play"}
      >
        {props.playing ? "⏸ pause" : "▶ play"}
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
              <button type="button" class="image-toggle" onClick={() => toggle(img.name)}>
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
                  class="image-toggle"
                  aria-label={`hide ${img.label}`}
                  title={`hide ${img.label}`}
                  onPointerDown={(event) => event.stopPropagation()}
                  onClick={() => toggle(img.name)}
                >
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
    <Card title="measurements">
      <table>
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
                <table>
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

  // blob-fetch every stem wav next to its waveform artifact
  useEffect(() => {
    if (stems.length === 0) return;
    let cancelled = false;
    const urls: Record<string, string> = {};
    const created: string[] = [];
    void (async () => {
      await Promise.all(
        stems.map(async (path) => {
          const wav = path.replace(/-wave\.png$/, ".wav");
          try {
            const url = await api.fetchArtifactBlobUrl(s.account, s.season, wav);
            if (cancelled) URL.revokeObjectURL(url);
            else {
              urls[path] = url;
              created.push(url);
            }
          } catch {
            /* stem missing: that row simply stays silent */
          }
        }),
      );
      if (cancelled) created.forEach((url) => URL.revokeObjectURL(url));
      else setStemSrc((prev) => ({ ...prev, ...urls }));
    })();
    return () => {
      cancelled = true;
    };
  }, [stems, s.account, s.season]);

  // set the same position on master + all stems so they never desync
  const seekAll = (seconds: number) => {
    const master = audioRef.current;
    if (!master) return;
    const t = Math.min(Math.max(0, seconds), master.duration || 0);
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
      <Card title="asr">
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
      void el.play();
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

  /** transport volume: scales every stem (the master is muted), keeps per-stem
   * sliders in sync so nothing snaps when the user touches a single one. */
  const setMasterVolume = (value: number) => {
    setStemVolumes(Object.fromEntries(stems.map((path) => [path, value])));
    stemRefs.current.forEach((el) => {
      el.volume = value;
    });
  };

  // seek by clicking/dragging anywhere on a stem image (x = track time)
  const stemFraction = duration > 0 ? currentTime / duration : 0;
  const stemSeekFrom = (event: { clientX: number; currentTarget: HTMLElement }) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width > 0) seekAll(((event.clientX - rect.left) / rect.width) * duration);
  };

  return (
    <>
      <Card title="stems">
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
          volume={stemVolumes[stems[0]] ?? 1}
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
      <Card title="lyrics">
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
                    togglePlay();
                  }}
                >
                  {fmtPrecise(line.start)}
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
                          togglePlay();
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
      <Card title="images">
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
                <div class="muted">{img.name}</div>
              </button>
            ))}
          </div>
        )}
      </Card>
      <ImageDetails status={s} selected={active} />
    </>
  );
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
      <Card title="details">
        <p class="muted">select an image to see its analysis details.</p>
      </Card>
    );
  }
  const img = s.images.find((candidate) => candidate.name === props.selected);
  return (
    <Card title={`details: ${props.selected}`}>
      <table>
        <tbody>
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
      <table>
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

function VideosTab(props: { status: SeasonStatus; reload: () => void }) {
  const s = props.status;
  const [selected, setSelected] = useState<string>("");
  const [promptText, setPromptText] = useState("");
  const [captionText, setCaptionText] = useState("");
  const [requestText, setRequestText] = useState("");
  const [responseText, setResponseText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  // edit mode for prompts/captions (PLAN-UI phase 3)
  const [editing, setEditing] = useState<"" | "prompt" | "caption">("");
  const [draft, setDraft] = useState("");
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
          ["full", "⇔", "full card width"],
          ["viewport", "⛶", "fit viewport height"],
          ["half", "½", "half-viewport height"],
        ] as [VideoFit, string, string][]
      ).map(([mode, glyph, label]) => (
        <button
          key={mode}
          type="button"
          class={`fit-button small${fitMode === mode ? " active" : ""}`}
          aria-pressed={fitMode === mode}
          title={label}
          onClick={() => chooseFit(mode)}
        >
          {glyph}
        </button>
      ))}
    </span>
  );

  const loadSeqRef = useRef(0);

  const load = useCallback(
    (episode: string) => {
      const seq = ++loadSeqRef.current; // drops late responses when switching episodes fast
      setPromptText("");
      setCaptionText("");
      setRequestText("");
      setResponseText("");
      setError("");
      setEditing("");
      setDraft("");
      setPlaying("");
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

  /** A wire response was captured when the manifest entry carries one. */
  function hasResponse(episode: string): boolean {
    const ep = s.episodes.find((item) => item.id === episode);
    const v = (ep?.video ?? {}) as Record<string, unknown>;
    return Boolean(v.wire_response);
  }

  /** Playable video file name for an episode, or "" when it has no video yet. */
  function videoFile(episode: string): string {
    const ep = s.episodes.find((item) => item.id === episode);
    const v = (ep?.video ?? {}) as Record<string, unknown>;
    const file = typeof v.file === "string" ? v.file : "";
    // the manifest entry exists but the file may be missing on disk; the
    // videos list is the source of truth for what is actually playable
    return file && s.videos.some((candidate) => candidate.name === file) ? file : "";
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
    load(ep.id); // load() clears playing first; final setPlaying wins within the batch
    setPlaying(videoFile(ep.id));
  }

  function selectFile(name: string) {
    setSelected(name);
    load("");
    setPlaying(name);
  }

  // blob-fetch playback under bearer auth (a <video src> can't send headers)
  useEffect(() => {
    if (!playing) return;
    let cancelled = false;
    let objectUrl = "";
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

  return (
    <>
      <Card title="videos">
        {s.episodes.length === 0 && s.videos.length === 0 ? (
          <p class="muted">no analysis yet — run “audio” in the workspace tab.</p>
        ) : (
          <table class="video-table">
            <thead>
              <tr>
                <th>episode</th>
                <th>from</th>
                <th>to</th>
                <th>len</th>
                <th>state</th>
                <th>size</th>
                <th>file</th>
                <th>error</th>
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
                    <td class="mono">
                      {vf ? `${Math.round(vf.size / 1024 / 1024)} MB` : "—"}
                    </td>
                    <td class="mono" title={file || undefined}>
                      {file ?? "no video yet"}
                    </td>
                    <td class="error-cell" title={err || undefined}>
                      {err}
                    </td>
                  </tr>
                );
              })}
              {s.videos
                .filter((v) => !s.episodes.some((ep) => videoFile(ep.id) === v.name))
                .map((v) => (
                  <tr
                    key={v.name}
                    class={v.name === selected ? "active" : ""}
                    tabIndex={0}
                    role="button"
                    aria-pressed={v.name === selected}
                    onClick={() => selectFile(v.name)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        selectFile(v.name);
                      }
                    }}
                  >
                    <td colspan={4}>—</td>
                    <td>
                      <Badge state={v.state} />
                    </td>
                    <td class="mono">{Math.round(v.size / 1024 / 1024)} MB</td>
                    <td class="mono">{v.name}</td>
                    <td class="error-cell" />
                  </tr>
                ))}
            </tbody>
          </table>
        )}
      </Card>
          {selEp ? (
            <Card title="provider details">
              <table>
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
          {detailName ? (
            <Card title="video details">
              {videoDetailError ? (
                <ErrorText error={videoDetailError} />
              ) : videoDetail ? (
                <table>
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
          {selEp || selFile ? (
            <Card title="video">
              {detailName ? (
                <>
                  {selFile ? (
                    <p class="muted">
                      {selFile.name} · {Math.round(selFile.size / 1024 / 1024)} MB ·{" "}
                      <Badge state={selFile.state} />
                    </p>
                  ) : null}
                  <div class="video-controls-row">
                    <div class="row" style={{ marginLeft: "auto" }}>
                      {fitButtons}
                      <button class="subtle small" onClick={() => setPlaying("")}>
                        hide video
                      </button>
                    </div>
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
                  <div class="row" style={{ marginLeft: "auto" }}>
                    {fitButtons}
                    <button onClick={() => setPlaying(videoFile(selected))}>
                      play {videoFile(selected)}
                    </button>
                  </div>
                </div>
              )}
            </Card>
          ) : null}
          {selEp ? (
            <Card title="prompt">
              <div class="row" style={{ margin: "0 0 10px" }}>
                <button disabled={Boolean(busy)} onClick={() => regenerate("prompts")}>
                  {busy === "prompts" ? "regenerating…" : "regenerate prompt"}
                </button>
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
            </Card>
          ) : null}
          {selEp ? (
            <Card title="caption">
              <div class="row" style={{ margin: "0 0 10px" }}>
                <button disabled={Boolean(busy)} onClick={() => regenerate("caption")}>
                  {busy === "caption" ? "regenerating…" : "regenerate caption"}
                </button>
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
            </Card>
          ) : null}
          {selEp && hasRequest(selected) ? (
            <Card title="provider request">
              {requestText ? (
                <JsonPanel text={requestText} />
              ) : (
                <p class="muted">loading request…</p>
              )}
            </Card>
          ) : null}
          {selEp && hasResponse(selected) ? (
            <Card title="provider response">
              {responseText ? (
                <JsonPanel text={responseText} />
              ) : (
                <p class="muted">loading response…</p>
              )}
            </Card>
          ) : null}
      <ErrorText error={error} />
    </>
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
                  <span class="name">{f.path.split("/").pop()}</span>
                  <span class="meta">{Math.round(f.size / 1024)} KB</span>
                </button>
              </li>
            ))}
          </ul>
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
