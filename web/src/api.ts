// Typed client for the socials REST API (hand-synced with app/api_models.py).

export const API_PREFIX = "/api/v1";

export interface HealthResponse {
  status: string;
  llm_reachable: boolean;
}

export interface MessageResponse {
  message: string;
}

export interface Project {
  account: string;
  path: string;
}

export interface InitRequest {
  account: string;
  season: string;
  audio: string;
  image: string;
  style_image?: string;
  episodes?: number;
  episode_duration?: number;
  provider?: string;
  provider_model?: string;
  resolution?: string;
  aspect_ratio?: string;
  theme?: string;
}

export type Workflow = "analyze" | "asr" | "analyze-image" | "prompts" | "caption" | "video";

export interface RunRequest {
  workflow: Workflow;
  force?: boolean;
  episodes?: string;
  preview?: boolean;
  device?: string;
  align?: boolean;
  no_compress?: boolean;
}

export type RunState = "queued" | "running" | "succeeded" | "failed" | "lost";

export interface RunStatus {
  id: string;
  workflow: string;
  account: string;
  season: string;
  status: RunState;
  started_at: string;
  finished_at: string;
  error: string;
}

export interface EpisodeStatus {
  id: string;
  start: number;
  end: number;
  prompt_exists: boolean;
  caption_exists: boolean;
  video: Record<string, unknown> | null;
}

export interface SeasonStatus {
  account: string;
  season: string;
  config_exists: boolean;
  analysis_exists: boolean;
  episodes: EpisodeStatus[];
  image_analysis: Record<string, boolean>;
  captions_exist: boolean;
  prompts_exist: boolean;
  videos: { name: string; size: number }[];
  runs: RunStatus[];
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let apiKey = "";

export function setApiKey(key: string): void {
  apiKey = key;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { ...(init?.headers as Record<string, string>) };
  if (apiKey) headers["authorization"] = `Bearer ${apiKey}`;
  if (init?.body !== undefined) headers["content-type"] = "application/json";
  const res = await fetch(`${API_PREFIX}${path}`, { ...init, headers });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = (await res.json()) as { detail?: string };
      if (data.detail) detail = data.detail;
    } catch {
      // non-json error body; keep statusText
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  health: (): Promise<HealthResponse> => request("/health"),

  projects: (): Promise<Project[]> => request("/projects"),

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

  promptText: (account: string, season: string, episode: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/prompts/${episode}`),

  captionText: (account: string, season: string, episode: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/captions/${episode}`),

  /** Captured provider wire request (exact payload sent for the episode). */
  requestJson: (account: string, season: string, episode: string): Promise<string> =>
    fetchText(`/projects/${account}/seasons/${season}/requests/${episode}`),

  videoUrl: (account: string, season: string, name: string): string =>
    `${API_PREFIX}/projects/${account}/seasons/${season}/videos/${encodeURIComponent(name)}`,
};

async function fetchText(path: string): Promise<string> {
  const headers: Record<string, string> = {};
  if (apiKey) headers["authorization"] = `Bearer ${apiKey}`;
  const res = await fetch(`${API_PREFIX}${path}`, { headers });
  if (!res.ok) throw new ApiError(res.status, res.statusText);
  return res.text();
}

const TERMINAL: ReadonlySet<RunState> = new Set(["succeeded", "failed", "lost"]);

export function isTerminal(run: RunStatus): boolean {
  return TERMINAL.has(run.status);
}

/** Poll a run until it finishes; calls onTick with each state. */
export async function pollRun(
  id: string,
  onTick?: (run: RunStatus) => void,
  intervalMs = 2000
): Promise<RunStatus> {
  // eslint-disable-next-line no-constant-condition
  while (true) {
    const run = await api.run(id);
    onTick?.(run);
    if (isTerminal(run)) return run;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}