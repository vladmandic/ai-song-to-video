// Typed client for the socials REST API (hand-synced with app/api_models.py).

import { signal } from "@preact/signals";

export const API_PREFIX = "/api/v1";

export interface HealthResponse {
  status: string;
  llm_reachable: boolean;
  /** server startup `--all` default for hidden (`_`-prefixed) projects:
   * the topbar filter toggle starts pressed with this value */
  show_hidden: boolean;
}

/** Serialize the hidden-projects filter override: null/undefined = follow
 * the server's startup default, so the query parameter is omitted. */
function allQuery(all: boolean | null | undefined): string {
  return all === null || all === undefined ? "" : `?show_all=${all ? "true" : "false"}`;
}

export interface Settings {
  model: string;
  base_url: string;
  /** stored llm key fallback; the api_key_env var wins at read time */
  api_key: string;
  api_key_env: string;
  /** shared torch device for the local-GPU workflows (asr, dlss); "" = auto */
  device: string;
  /** manual ffmpeg/ffprobe path override; empty = resolve from PATH */
  ffmpeg_path: string;
  /** 7c codec family: av1, x265 or x264 */
  codec: string;
  /** hardware encoder first, software fallback */
  codec_hw: boolean;
  /** 0-10; higher is better quality, larger files */
  codec_quality: number;
}

export interface SeasonConfig {
  provider: string;
  provider_model: string;
  resolution: string;
  aspect_ratio: string;
  /** video render backend: "online" (provider API) or "local" (tela) */
  video_backend: string;
  /** local backend sub-mode: "serve" (daemon) or "render" (per-episode) */
  tela_mode: "serve" | "render";
  /** local backend: tela model folder (--models) */
  tela_models_dir: string;
  /** local backend: tela checkpoint (--checkpoint) */
  tela_checkpoint: string;
  /** local backend: tela lora spec (--lora) */
  tela_lora: string;
  /** local backend: render width in pixels (--size) */
  tela_width: number;
  /** local backend: render height in pixels (--size) */
  tela_height: number;
  /** local backend: diffusion steps (--steps) */
  tela_steps: number;
  /** local backend: --spark flag */
  tela_spark: boolean;
  /** local backend: relayvsr upscaler */
  tela_upscaler: boolean;
  /** local backend: extra `tela render` flags appended verbatim */
  tela_extra_args: string;
  episode_count: number;
  episode_duration: number;
  prompt_hints: string;
  /** prompts workflow: appended to every system prompt */
  system_instructions: string;
  /** prompts workflow: appended to every user prompt */
  prompt_instructions: string;
  /** guides workflow: per-episode ranges sampled at guide-generation time */
  /** lyrics channel: percent of lyric cues that may become on-screen text */
  text_share_min: number;
  text_share_max: number;
  /** narrative channel: percent of beats that may carry caption text */
  narrative_share_min: number;
  narrative_share_max: number;
  cuts_min: number;
  cuts_max: number;
  character_min: number;
  character_max: number;
  /** dlss step: operation chain (subset of n/f/s); "" disables the step */
  dlss_ops: string;
  /** dlss step: SuperRes upscale factor (1.0-4.0) */
  dlss_vsr_scale: number;
  /** dlss step: FrameGen interpolation multiplier */
  dlss_fg_factor: number;
  /** dlss NeuralRender knobs: 0..2, 1 = the pipeline default */
  dlss_nr_intensity: number;
  dlss_nr_colour: number;
  dlss_nr_local_tone: number;
  dlss_nr_skin_structure: number;
  /** watermark burned into the raw renders by the finalize step */
  watermark_enabled: boolean;
  watermark_image: string;
  watermark_position: string;
  /** fraction of the render width the watermark occupies */
  watermark_scale: number;
  watermark_opacity: number;
  /** edge inset around the anchored frame edge(s) */
  watermark_padding: number;
  song: string;
  song_file: string;
  /** season mode: "audio" (song-driven) or "story" (text-driven, no song) */
  mode: string;
  /** story seasons: the season's total length in seconds */
  story_total_duration: number;
  /** season story/genre tone (both modes) */
  story_tone: string;
  /** story seasons: desired provider-audio score/sfx direction */
  sound_direction: string;
  /** story seasons: "episodic" | "serialized" beat scaffolding */
  arc_style: string;
}

/** The defaults-managed season-config keys, grouped by the UI sections that
 *  manage them ("set default" / "reset" targets; the server persists exactly
 *  these into project/defaults.json). */
export const PROVIDER_DEFAULT_KEYS = [
  "provider",
  "provider_model",
  "resolution",
  "aspect_ratio",
  "video_backend",
  "tela_mode",
  "tela_models_dir",
  "tela_checkpoint",
  "tela_lora",
  "tela_width",
  "tela_height",
  "tela_steps",
  "tela_spark",
  "tela_upscaler",
  "tela_extra_args",
] as const satisfies ReadonlyArray<keyof SeasonConfig>;

export const TWEAKS_DEFAULT_KEYS = [
  "text_share_min",
  "text_share_max",
  "narrative_share_min",
  "narrative_share_max",
  "cuts_min",
  "cuts_max",
  "character_min",
  "character_max",
] as const satisfies ReadonlyArray<keyof SeasonConfig>;

export const DLSS_DEFAULT_KEYS = [
  "dlss_ops",
  "dlss_vsr_scale",
  "dlss_fg_factor",
  "dlss_nr_intensity",
  "dlss_nr_colour",
  "dlss_nr_local_tone",
  "dlss_nr_skin_structure",
] as const satisfies ReadonlyArray<keyof SeasonConfig>;

/** the watermark IMAGE is per-season (its file lives in the season dir);
 *  only the burn placement options are defaults-managed */
export const WATERMARK_DEFAULT_KEYS = [
  "watermark_enabled",
  "watermark_position",
  "watermark_scale",
  "watermark_opacity",
  "watermark_padding",
] as const satisfies ReadonlyArray<keyof SeasonConfig>;

export type SeasonDefaults = Pick<
  SeasonConfig,
  (typeof PROVIDER_DEFAULT_KEYS)[number] | (typeof TWEAKS_DEFAULT_KEYS)[number] | (typeof DLSS_DEFAULT_KEYS)[number] | (typeof WATERMARK_DEFAULT_KEYS)[number]
>;

/** Pick the defaults-managed keys of one group out of a config (the
 *  "set default" payload of that section). */
export function pickDefaults<K extends keyof SeasonDefaults>(
  source: SeasonDefaults,
  keys: readonly K[]
): Pick<SeasonDefaults, K> {
  const out = {} as Pick<SeasonDefaults, K>;
  for (const key of keys) out[key] = source[key];
  return out;
}

/** ffprobe facts about the season song; keys omitted when absent. */
export interface SongInfo {
  format_name?: string;
  duration?: string;
  size?: string;
  bit_rate?: string;
  codec_name?: string;
  sample_rate?: string;
  channels?: number;
  channel_layout?: string;
  bits_per_raw_sample?: string;
  /** embedded container tags (title/artist/album/...); {} when none */
  tags?: Record<string, string>;
}

/** Technical facts about a rendered video (matches ffmpeg.probe_video_info). */
export interface VideoInfo {
  format_name?: string;
  duration?: string;
  size?: string;
  bit_rate?: string;
  video_codec_name?: string;
  video_width?: number;
  video_height?: number;
  video_r_frame_rate?: string;
  video_fps?: number;
  audio_codec_name?: string;
  audio_sample_rate?: string;
  audio_channels?: number;
}

export type UploadField = "audio" | "image" | "style_image" | "watermark";

export interface MessageResponse {
  message: string;
}

export interface Project {
  account: string;
  path: string;
  /** the account's character name (empty when none is set yet) */
  character: string;
  /** dominant color of the character image as "#rrggbb" ("" when none/undecodable); tints the card */
  tint?: string;
  /** delivered final videos across all of the account's seasons */
  final_videos: number;
}

/** One season row of the home grid: the card renders a mode icon + tint. */
export interface SeasonSummary {
  /** the season delivered at least one final video */
  has_final_video: boolean;
  id: string;
  mode: string;
}

/** One reusable character artwork server-side (create-form "existing" picker). */
export interface Character {
  name: string;
  account: string;
  /** project-root-relative path of the character image */
  image: string;
}

export interface InitRequest {
  account: string;
  season: string;
  /** path to the source song; story seasons have none */
  audio?: string;
  image: string;
  style_image?: string;
  episodes?: number | "auto";
  episode_duration?: number;
  /** "audio" (default) or "story": text-driven seasons without a song */
  mode?: string;
  /** story seasons: total season length; episodes = ceil(total/episode_duration) */
  total_duration?: number;
  story_tone?: string;
  sound_direction?: string;
  arc_style?: string;
  provider?: string;
  provider_model?: string;
  resolution?: string;
  aspect_ratio?: string;
  /** video render backend: "online" (default) or "local" (tela) */
  video_backend?: string;
  /** local backend sub-mode: "serve" (default) or "render" */
  tela_mode?: "serve" | "render";
  tela_models_dir?: string;
  tela_checkpoint?: string;
  tela_lora?: string;
  tela_width?: number;
  tela_height?: number;
  tela_steps?: number;
  tela_spark?: boolean;
  tela_upscaler?: boolean;
  tela_extra_args?: string;
  prompt_hints?: string;
  system_instructions?: string;
  prompt_instructions?: string;
  character_name?: string;
  /** per-episode lyrics on-screen-text share range sampled at run time */
  text_share_min?: number;
  text_share_max?: number;
  /** per-episode narrative-caption share range sampled at run time */
  narrative_share_min?: number;
  narrative_share_max?: number;
  /** per-episode camera-cuts range sampled at run time */
  cuts_min?: number;
  cuts_max?: number;
  /** per-episode character-presence range sampled at run time */
  character_min?: number;
  character_max?: number;
}

export type Workflow =
  | "init"
  | "madmom"
  | "audio"
  | "image"
  | "asr"
  | "guides"
  | "prompts"
  | "caption"
  | "video"
  | "dlss"
  | "finalize";

export interface RunRequest {
  workflow: Workflow;
  force?: boolean;
  episodes?: string;
  preview?: boolean;
  device?: string;
  align?: boolean;
  no_compress?: boolean;
  /** prompts/video: send song segments as reference audio; omit = season config */
  ref_audio?: boolean;
  /** prompts: feed extracted lyrics as cues; false = ignore them entirely */
  use_lyrics?: boolean;
  /** prompts/video: vocals stem as a second reference audio for lip-sync */
  ref_vocals?: boolean;
  /** caption: hashtags used verbatim instead of auto-generated ones */
  tags?: string;
}

export type RunState = "queued" | "running" | "succeeded" | "failed" | "lost";

/** One unit of the global work queue (server memory; lost on restart). */
export interface QueueItem {
  id: string;
  account: string;
  season: string;
  workflow: Workflow;
  status: "pending" | "running" | "succeeded" | "failed";
  error: string;
  /** informational outcome note (e.g. "reused": every step was already done) */
  note?: string;
  run_id: string;
}

/** Queue-add body: a season work unit with its run options. */
export interface QueueAdd {
  account: string;
  season: string;
  options: RunRequest;
}

export interface RunProgress {
  done: number;
  total: number;
  label: string;
  /** Intra-step fraction (0..1) of the current step when the tool reports it
   *  (tela serve jobs expose a live percentage); absent/0 = no detail. */
  detail?: number;
  /** The step the detail belongs to (the episode a local render is working
   *  on); empty when the run reports no intra-step progress. */
  step?: string;
}

export interface RunStatus {
  id: string;
  workflow: string;
  account: string;
  season: string;
  status: RunState;
  started_at: string;
  finished_at: string;
  error: string;
  /** informational outcome note (e.g. "reused": every step was already done) */
  note?: string;
  log_exists?: boolean;
  progress?: RunProgress | null;
}

export interface RunLog {
  id: string;
  status: string;
  truncated: boolean;
  text: string;
}

export interface AccountSummary {
  account: string;
  seasons: number;
  episodes_total: number;
  videos_done: number;
  failed_runs: number;
}

export interface EpisodeStatus {
  id: string;
  start: number;
  end: number;
  prompt_exists: boolean;
  caption_exists: boolean;
  /** the enhanced raw render exists and its dlss sidecar is fresh */
  dlss_exists: boolean;
  video: Record<string, unknown> | null;
}

export interface SeasonStatus {
  account: string;
  season: string;
  config_exists: boolean;
  analysis_exists: boolean;
  madmom_exists: boolean;
  /** season mode: "audio" or "story" (the whole UI branches on this) */
  mode: string;
  /** story seasons: the season's total length in seconds */
  story_total_duration: number;
  /** the configured episode duration (init step derivation) */
  episode_duration: number;
  /** the stored episode plan count (the init tab edits it) */
  episode_count: number;
  asr_exists: boolean;
  episodes: EpisodeStatus[];
  image_analysis: Record<string, boolean>;
  images: { name: string; size: number }[];
  captions_exist: boolean;
  /** season bible + every episode guideline exist */
  guides_exist: boolean;
  prompts_exist: boolean;
  /** where: "final" = delivered into video/, "full" = the season concat,
   *  "raw" = not-yet-finalized provider render; state "untracked" = no
   *  manifest entry claims the file (copied in by hand or left over) */
  videos: { name: string; size: number; state: string; where?: string }[];
  runs: RunStatus[];
  /** the season's dlss operation chain (n/f/s in run order; "" disables) */
  dlss_ops: string;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** Checkpoint + lora filenames inside a tela models folder */
export interface TelaModels {
  /** names in <models_dir>/diffusion_models */
  models: string[];
  /** names in <models_dir>/loras */
  loras: string[];
}

let apiKey = "";

/** Reactive mirror of the bearer token so views can react to key changes. */
export const apiKeySignal = signal("");

export function setApiKey(key: string): void {
  apiKey = key;
  apiKeySignal.value = key;
}

/** Extract a usable message from a FastAPI error body (string or 422 array). */
async function errorDetail(res: Response): Promise<string> {
  // statusText is empty for every HTTP/2 response: the status fallback must
  // never render as a blank error line
  let detail = res.statusText || `HTTP ${res.status}`;
  try {
    const data = (await res.json()) as { detail?: unknown };
    if (typeof data.detail === "string" && data.detail) detail = data.detail;
    else if (Array.isArray(data.detail) && data.detail.length > 0) {
      const first = data.detail[0] as { msg?: string };
      detail = first?.msg ?? JSON.stringify(data.detail);
    }
  } catch {
    // non-json error body; keep the statusText/status fallback
  }
  return detail;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { ...(init?.headers as Record<string, string>) };
  if (apiKey) headers["authorization"] = `Bearer ${apiKey}`;
  // only string bodies are assumed JSON: FormData/URLSearchParams carry their
  // own content-type (the multipart boundary must not be clobbered)
  if (typeof init?.body === "string") headers["content-type"] = "application/json";
  const res = await fetch(`${API_PREFIX}${path}`, { ...init, headers });
  if (!res.ok) throw new ApiError(res.status, await errorDetail(res));
  if (res.status === 204) return undefined as T;
  // an empty or non-JSON body (proxy/gateway mishap) is a contract break, not
  // a silent undefined: callers read fields off the result, and an undefined
  // there surfaces as a TypeError instead of this message
  if (!res.headers.get("content-type")?.includes("json")) {
    throw new ApiError(res.status, `unexpected non-JSON response from ${path}`);
  }
  return (await res.json()) as T;
}

export const api = {
  health: (): Promise<HealthResponse> => request("/health"),

  /** Hidden-projects filter (`all`): null = the server's `--all` default. */
  projects: (all?: boolean | null): Promise<Project[]> => request(`/projects${allQuery(all)}`),

  seasons: (account: string): Promise<SeasonSummary[]> => request(`/projects/${account}/seasons`),

  /** open the account's project dir in the desktop file manager */
  revealProject: (account: string): Promise<MessageResponse> =>
    request(`/projects/${encodeURIComponent(account)}/reveal`, { method: "post" }),

  /** record that a project was opened: the server logs `View: project=...` */
  view: (account: string, season: string): Promise<MessageResponse> =>
    request(`/projects/${encodeURIComponent(account)}/${encodeURIComponent(season)}/view`, {
      method: "post",
    }),

  /** every character across all accounts (newest first). Tolerates an older
   * server shape (plain root-relative paths) by deriving name/account from
   * the path so the picker never renders blank entries. */
  characters: async (all?: boolean | null): Promise<Character[]> => {
    const raw = (await request<string[] | Character[]>(`/characters${allQuery(all)}`)) ?? [];
    return raw.map((entry) => {
      if (typeof entry !== "string") return entry;
      const parts = entry.split("/");
      const file = (parts.at(-1) ?? entry).replace(/^char-/, "").replace(/\.[^.]+$/, "");
      return { name: file, account: parts[0] ?? "", image: entry };
    });
  },

  /** Checkpoint + lora filenames for the tela dropdowns. A missing folder
   * (or any server hiccup) resolves to null so callers keep the stored
   * values and render the dropdown from whatever it holds. */
  telaModels: async (modelsDir: string): Promise<TelaModels | null> => {
    try {
      return await request<TelaModels>(`/tela/models?models_dir=${encodeURIComponent(modelsDir)}`);
    } catch {
      return null;
    }
  },

  initSeason: (account: string, body: InitRequest): Promise<MessageResponse> =>
    request(`/projects/${account}/init`, { method: "POST", body: JSON.stringify(body) }),

  seasonStatus: (account: string, season: string): Promise<SeasonStatus> =>
    request(`/projects/${account}/seasons/${season}/status`),

  startRun: (account: string, season: string, body: RunRequest): Promise<RunStatus> =>
    request(`/projects/${account}/seasons/${season}/runs`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  listRuns: (account: string, season: string): Promise<RunStatus[]> =>
    request(`/projects/${account}/seasons/${season}/runs`),

  run: (id: string): Promise<RunStatus> => request(`/runs/${id}`),

  cancelRun: (id: string): Promise<RunStatus> =>
    request(`/runs/${id}/cancel`, { method: "POST" }),

  runLog: (id: string): Promise<RunLog> => request(`/runs/${id}/log`),

  /** Global queue: list all queued work units across projects. */
  queue: (): Promise<QueueItem[]> => request("/queue"),

  /** Add one work unit to the queue. */
  queueAdd: (body: QueueAdd): Promise<QueueItem[]> =>
    request("/queue", { method: "POST", body: JSON.stringify(body) }),

  /** Drain the whole queue serially (one run at a time, in order). */
  queueRun: (): Promise<QueueItem[]> => request("/queue/run", { method: "POST" }),

  /** Drain just one pending queue item. */
  queueRunItem: (id: string): Promise<QueueItem[]> =>
    request(`/queue/${id}/run`, { method: "POST" }),

  /** Remove one pending queue item. */
  queueRemove: (id: string): Promise<QueueItem[]> => request(`/queue/${id}`, { method: "DELETE" }),

  /** Clear the queue (pending + finished; an in-flight run keeps going). */
  queueClear: (): Promise<QueueItem[]> => request("/queue", { method: "DELETE" }),

  dashboard: (all?: boolean | null): Promise<AccountSummary[]> => request(`/dashboard${allQuery(all)}`),

  promptText: (account: string, season: string, episode: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/prompts/${episode}`),

  captionText: (account: string, season: string, episode: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/captions/${episode}`),

  /** Overwrite an existing text artifact (prompt/caption); plain-text body. */
  putText: async (path: string, text: string): Promise<MessageResponse> => {
    const headers: Record<string, string> = { "content-type": "text/plain" };
    if (apiKey) headers["authorization"] = `Bearer ${apiKey}`;
    const res = await fetch(`${API_PREFIX}${path}`, {
      method: "PUT",
      headers,
      body: text,
    });
    if (!res.ok) throw new ApiError(res.status, await errorDetail(res));
    if (!res.headers.get("content-type")?.includes("json")) {
      throw new ApiError(res.status, "unexpected non-JSON response");
    }
    return (await res.json()) as MessageResponse;
  },

  /** Remove an episode's prompt (+ caption); a later prompts run recreates it. */
  deletePrompt: (
    account: string,
    season: string,
    episode: string
  ): Promise<MessageResponse> =>
    request(`/projects/${account}/seasons/${season}/prompts/${episode}`, { method: "DELETE" }),

  putPrompt: (account: string, season: string, episode: string, text: string) =>
    api.putText(`/projects/${account}/seasons/${season}/prompts/${episode}`, text),

  putCaption: (account: string, season: string, episode: string, text: string) =>
    api.putText(`/projects/${account}/seasons/${season}/captions/${episode}`, text),

  /** Save a hand-edited season bible (server validates the JSON schema). */
  putSeasonGuide: (account: string, season: string, guide: string): Promise<MessageResponse> =>
    request(`/projects/${account}/seasons/${season}/guides`, {
      method: "PUT",
      body: guide,
    }),

  /** Save a hand-edited episode guideline (server validates the JSON schema). */
  putEpisodeGuide: (
    account: string,
    season: string,
    episode: string,
    guide: string
  ): Promise<MessageResponse> =>
    request(`/projects/${account}/seasons/${season}/guides/${episode}`, {
      method: "PUT",
      body: guide,
    }),

  /** Captured provider wire request (exact payload sent for the episode). */
  requestJson: (account: string, season: string, episode: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/requests/${episode}`),

  /** Captured provider response (request id, status, raw payload). */
  responseJson: (account: string, season: string, episode: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/responses/${episode}`),

  videoUrl: (account: string, season: string, name: string): string =>
    `${API_PREFIX}/projects/${account}/seasons/${season}/videos/${encodeURIComponent(name)}`,

  /** Technical facts about a rendered video (resolution/codecs/duration/...). */
  getVideoInfo: (account: string, season: string, name: string): Promise<VideoInfo> =>
    request(`/projects/${account}/seasons/${season}/videos/${encodeURIComponent(name)}/info`),

  /** Technical facts about the song file (codec/bitrate/channels/...). */
  getSongInfo: (account: string, season: string): Promise<SongInfo> =>
    request(`/projects/${account}/seasons/${season}/song/info`),

  /** Embedded cover image url (404 when the song carries none). */
  artworkUrl: (account: string, season: string): string =>
    `${API_PREFIX}/projects/${account}/seasons/${season}/song/artwork`,

  /** Remove a video file; its manifest entry resets to ungenerated. */
  deleteVideo: (account: string, season: string, name: string): Promise<MessageResponse> =>
    request(`/projects/${account}/seasons/${season}/videos/${encodeURIComponent(name)}`, {
      method: "DELETE",
    }),

  getSeasonConfig: (account: string, season: string): Promise<SeasonConfig> =>
    request(`/projects/${account}/seasons/${season}/config`),

  /** Partial update: the server only touches the keys present in the body,
   *  so each editor should PUT just the fields it owns. */
  putSeasonConfig: (
    account: string,
    season: string,
    body: Partial<SeasonConfig>
  ): Promise<MessageResponse> =>
    request(`/projects/${account}/seasons/${season}/config`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  deleteProject: (account: string, confirm: string): Promise<MessageResponse> =>
    request(`/projects/${account}?confirm=${encodeURIComponent(confirm)}`, { method: "DELETE" }),

  deleteSeason: (
    account: string,
    season: string,
    confirm: string
  ): Promise<MessageResponse> =>
    request(
      `/projects/${account}/seasons/${season}?confirm=${encodeURIComponent(confirm)}`,
      { method: "DELETE" }
    ),

  copySeason: (
    account: string,
    season: string,
    body: { target: string; copy_audio?: boolean; copy_video?: boolean }
  ): Promise<MessageResponse> =>
    request(`/projects/${account}/seasons/${season}/copy`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  /** Download URL for the season zip export (prompt/caption bundle). */
  exportUrl: (account: string, season: string): string =>
    `${API_PREFIX}/projects/${account}/seasons/${season}/export`,

  getSettings: (): Promise<Settings> => request("/settings"),

  /** Effective project defaults (hardcoded values + defaults.json overrides):
   *  the "reset" targets and the new-project form prefill. */
  getDefaults: (): Promise<SeasonDefaults> => request("/defaults"),

  /** Store the defaults-managed keys as the project defaults; omitted keys
   *  keep their stored value. */
  putDefaults: (body: Partial<SeasonDefaults>): Promise<MessageResponse> =>
    request("/defaults", { method: "PUT", body: JSON.stringify(body) }),

  putSettings: (body: {
    model?: string;
    base_url?: string;
    api_key?: string;
    device?: string;
    ffmpeg_path?: string;
    codec?: string;
    codec_hw?: boolean;
    codec_quality?: number;
  }): Promise<MessageResponse> =>
    request("/settings", { method: "PUT", body: JSON.stringify(body) }),

  /** Test the LLM settings the user is looking at (drafted values win over
   *  the stored ones, which is what /health answers for). */
  testSettings: (body: { model?: string; base_url?: string; api_key?: string }): Promise<HealthResponse> =>
    request("/settings/test", { method: "POST", body: JSON.stringify(body) }),

  /** Upload one file (audio/image/style_image); returns the stored server path. */
  uploadFile: async (
    account: string,
    season: string,
    field: UploadField,
    file: File
  ): Promise<string> => {
    const form = new FormData();
    form.append(field, file, file.name);
    const headers: Record<string, string> = {};
    if (apiKey) headers["authorization"] = `Bearer ${apiKey}`;
    const res = await fetch(
      `${API_PREFIX}/projects/${account}/seasons/${season}/upload`,
      { method: "POST", headers, body: form }
    );
    if (!res.ok) throw new ApiError(res.status, await errorDetail(res));
    // same contract as request(): a non-JSON 2xx must not throw a raw
    // SyntaxError past the uniform error handling
    if (!res.headers.get("content-type")?.includes("json")) {
      throw new ApiError(res.status, "upload failed (no path returned)");
    }
    const data = (await res.json()) as { uploads: { field: string; path: string }[] };
    if (!data.uploads?.length) throw new ApiError(res.status, "upload failed (no path returned)");
    return data.uploads[0].path;
  },

  /** Fetch an authenticated URL with headers and hand back an object URL.
   *  Used for <video>/<audio>/<img> sources that can't carry auth headers. */
  fetchBlobUrl: async (url: string): Promise<string> => {
    const headers: Record<string, string> = {};
    if (apiKey) headers["authorization"] = `Bearer ${apiKey}`;
    const res = await fetch(url, { headers });
    if (!res.ok) throw new ApiError(res.status, await errorDetail(res));
    return URL.createObjectURL(await res.blob());
  },

  /** Fetch the video with auth headers and hand back an object URL for <video>. */
  fetchVideoBlobUrl: (account: string, season: string, name: string): Promise<string> =>
    api.fetchBlobUrl(api.videoUrl(account, season, name)),

  /** Account-level character image (newest char-* across seasons); 404 if none. */
  characterUrl: (account: string): string => `${API_PREFIX}/projects/${account}/character`,

  fetchCharacterBlobUrl: (account: string): Promise<string> =>
    api.fetchBlobUrl(api.characterUrl(account)),

  listArtifacts: (account: string, season: string): Promise<ArtifactFile[]> =>
    request(`/projects/${account}/seasons/${season}/artifacts`),

  artifactBlobUrl: (account: string, season: string, path: string): string =>
    `${API_PREFIX}/projects/${account}/seasons/${season}/artifact?path=${encodeURIComponent(path)}`,

  /** Fetch one artifact file (image/audio/text) as an authenticated object URL. */
  fetchArtifactBlobUrl: (account: string, season: string, path: string): Promise<string> =>
    api.fetchBlobUrl(api.artifactBlobUrl(account, season, path)),

  /** Fetch a text artifact (json/txt/log) as a string. */
  artifactText: (account: string, season: string, path: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/artifact?path=${encodeURIComponent(path)}`),

  /** Embedded song cover art as an authenticated object URL (404 when none). */
  fetchArtworkBlobUrl: (account: string, season: string): Promise<string> =>
    api.fetchBlobUrl(api.artworkUrl(account, season)),
};

export interface ArtifactFile {
  path: string;
  size: number;
}

async function fetchText(path: string): Promise<string> {
  const headers: Record<string, string> = {};
  if (apiKey) headers["authorization"] = `Bearer ${apiKey}`;
  const res = await fetch(`${API_PREFIX}${path}`, { headers });
  if (!res.ok) throw new ApiError(res.status, await errorDetail(res));
  return res.text();
}

const TERMINAL: ReadonlySet<RunState> = new Set(["succeeded", "failed", "lost"]);
const KNOWN: ReadonlySet<RunState> = new Set(["queued", "running", "succeeded", "failed", "lost"]);

export function isTerminal(run: RunStatus): boolean {
  // unknown statuses are treated as final so pollRun can't spin forever
  return !KNOWN.has(run.status) || TERMINAL.has(run.status);
}

/** Any run of the season that is still queued/running (server truth). */
export function activeRunOf(runs: { status: string }[]): boolean {
  return runs.some((r) => r.status === "queued" || r.status === "running");
}

/** Poll season status while *predicate* holds; calls onStatus with each fresh
 *  poll. The onStatus contract requires synchronous signal writes only (the
 *  react-hooks rules reject callbacks that write signals after an await).
 *  Returns a stop function; the caller wraps its own abort/ref checks. */
export function pollSeasonStatus(
  account: string,
  season: string,
  onStatus: (s: SeasonStatus) => void,
  predicate: (s: SeasonStatus) => boolean,
  intervalMs = 2000
): () => void {
  let stopped = false;
  let errors = 0;
  const tick = async () => {
    if (stopped) return;
    let fresh: SeasonStatus;
    try {
      fresh = await api.seasonStatus(account, season);
      errors = 0;
    } catch {
      if (stopped) return; // transient failures must not stop the loop
      // ...but a permanent one (season deleted, bearer key changed) would spin
      // forever: give up after the same budget pollRun uses
      if (++errors >= MAX_CONSECUTIVE_ERRORS) return;
      schedule();
      return;
    }
    if (stopped) return;
    let keepGoing: boolean;
    try {
      onStatus(fresh);
      keepGoing = predicate(fresh);
    } catch {
      // a throwing consumer must not silently end the stream
      keepGoing = true;
    }
    if (keepGoing) schedule();
  };
  const schedule = () => setTimeout(() => void tick(), intervalMs);
  void tick();
  return () => {
    stopped = true;
  };
}

const MAX_POLL_TICKS = 5400; // ~3h at the 2s default interval
const MAX_CONSECUTIVE_ERRORS = 5;

/** Subscribe to a run's SSE event stream until it reaches a terminal state.
 *  Resolves false when the stream died before the run finished (the caller
 *  should fall back to polling). EventSource cannot send headers, so this is
 *  only usable without bearer auth. */
export function subscribeRun(
  id: string,
  onTick: (run: RunStatus) => void
): Promise<{ run: RunStatus | null; closed: boolean }> {
  return new Promise((resolve) => {
    let es: EventSource;
    try {
      es = new EventSource(`${API_PREFIX}/runs/${id}/events`);
    } catch {
      // unusable stream (e.g. Node's EventSource rejects relative URLs):
      // the caller falls back to polling
      resolve({ run: null, closed: true });
      return;
    }
    const finish = (run: RunStatus | null, closed: boolean) => {
      es.close();
      resolve({ run, closed });
    };
    es.onmessage = (ev: MessageEvent<string>) => {
      try {
        const run = JSON.parse(ev.data) as RunStatus;
        onTick(run);
        if (isTerminal(run)) finish(run, false);
      } catch {
        // ignore malformed frames; the stream keeps going
      }
    };
    es.onerror = () => finish(null, true);
  });
}

/** Poll a run until it finishes; calls onTick with each state.
 *  Transient poll errors are tolerated (a stuck client shouldn't abandon a
 *  server-side run); only repeated failures abort. */
export async function pollRun(
  id: string,
  onTick?: (run: RunStatus) => void,
  intervalMs = 2000
): Promise<RunStatus> {
  // PLAN-UI phase 7: prefer the SSE stream when it is usable (no bearer
  // auth - EventSource cannot send headers); fall back to polling when the
  // stream is unavailable or drops before the run finishes.
  if (!apiKey && typeof EventSource !== "undefined") {
    const streamed = await subscribeRun(id, (run) => onTick?.(run));
    if (streamed.run) return streamed.run;
  }
  const maxTicks = MAX_POLL_TICKS;
  let ticks = 0;
  let errors = 0;
  while (true) {
    let run: RunStatus;
    try {
      run = await api.run(id);
      errors = 0;
    } catch (err) {
      // a permanent 4xx (unknown run id after a server restart) will not fix
      // itself: fail fast instead of burning the whole retry budget
      const permanent = err instanceof ApiError && err.status >= 400 && err.status < 500 && err.status !== 408;
      if (permanent || ++errors >= MAX_CONSECUTIVE_ERRORS) throw err;
      await new Promise((resolve) => setTimeout(resolve, intervalMs));
      continue;
    }
    onTick?.(run);
    if (isTerminal(run)) return run;
    if (++ticks > maxTicks) {
      return { ...run, status: "lost", error: "polling timed out" };
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}