"""Pydantic request/response models for the REST API (docs/PLAN-5.md step 2).

Hand-synced with the API surface and the web client's api.ts. Kept free of
app/config imports so request validation stays standalone.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

RUN_WORKFLOWS = (
    "init",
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
)
RUN_STATUSES = ("queued", "running", "succeeded", "failed", "lost")


class CharacterItem(BaseModel):
    """One reusable character artwork found on the server."""

    name: str  # display name (season character_name or the char-<stem> identity)
    account: str  # the account the character belongs to
    image: str  # project-root-relative path of the character image


class InitRequest(BaseModel):
    """Workflow 1: create project + season (files referenced server-side)."""

    account: str = Field(default="", pattern=r"^[a-z0-9_-]*$")  # path param wins
    season: str = Field(pattern=r"^[a-z0-9_-]+$")
    # story seasons have no input song; the audio path is required otherwise
    audio: str = ""
    image: str  # path to the character image
    style_image: str = ""
    episodes: Annotated[int, Field(ge=1, le=99)] | Literal["auto"] = Field(default=8)
    # (0, 600] matches config._validate_season_fields for every entry point
    episode_duration: float = Field(default=15.0, gt=0, le=600)
    # story mode (docs/PLAN-9.md): text-driven season; episode plan derives
    # from total_duration (ceil), locked at creation
    mode: Literal["audio", "story"] = "audio"
    total_duration: float = Field(default=0.0, ge=0, le=59400)  # story: > 0 enforced server-side
    story_tone: str = Field(default="", max_length=500)
    sound_direction: str = Field(default="", max_length=500)
    arc_style: Literal["episodic", "serialized"] = "episodic"
    provider: str = "pixverse"
    provider_model: str = "v7"
    resolution: str = "1080p"
    aspect_ratio: str = "9:16"
    # video render backend (docs/PLAN-10.md): online = provider API, local = tela
    video_backend: Literal["online", "local"] = "online"
    # local backend sub-mode: tela serve daemon (default) or per-episode render
    tela_mode: Literal["serve", "render"] = "serve"
    # tela local-render knobs (app/tela.py consumes them); the string caps
    # match SeasonConfigRequest's 500-char cap: init accepting a longer string
    # would strand the season, since EVERY later config PUT (the UI always
    # sends the stored values back) would 422 on it
    tela_models_dir: str = Field(default="/mnt/models/tela", max_length=500)
    tela_checkpoint: str = Field(default="minimax-h3_singularity_ref2va_v3_pruned_int8.safetensors", max_length=500)
    tela_lora: str = Field(default="dmad_minimax_h3_4step_lora_critic_comfyui.safetensors:0.8:fold", max_length=500)
    tela_width: Annotated[int, Field(ge=64, le=8192)] = 1024
    tela_height: Annotated[int, Field(ge=64, le=8192)] = 768
    tela_steps: Annotated[int, Field(ge=1, le=64)] = 8
    tela_spark: bool = True
    tela_upscaler: bool = False
    tela_extra_args: str = Field(default="", max_length=8000)
    prompt_hints: str = Field(default="", max_length=500)
    system_instructions: str = Field(default="", max_length=4000)
    prompt_instructions: str = Field(default="", max_length=4000)
    character_name: str = Field(default="", max_length=200)
    # prompts-workflow tweaks: sampled per episode at run time
    text_share_min: Annotated[int, Field(ge=0, le=100)] = 40
    text_share_max: Annotated[int, Field(ge=0, le=100)] = 80
    narrative_share_min: Annotated[int, Field(ge=0, le=100)] = 20
    narrative_share_max: Annotated[int, Field(ge=0, le=100)] = 50
    cuts_min: Annotated[int, Field(ge=0, le=10)] = 2
    cuts_max: Annotated[int, Field(ge=0, le=10)] = 6
    character_min: Annotated[int, Field(ge=0, le=100)] = 50
    character_max: Annotated[int, Field(ge=0, le=100)] = 80


class RunRequest(BaseModel):
    """Trigger a workflow run for one season."""

    workflow: Literal[
        "init",
        "madmom",
        "audio",
        "image",
        "asr",
        "guides",
        "prompts",
        "caption",
        "video",
        "dlss",
        "finalize",
    ]
    force: bool = False
    episodes: str = ""  # comma filter (prompts/caption/video/dlss/finalize)
    preview: bool = False
    device: str = ""  # asr device override
    align: bool = False  # asr alignment pass
    no_compress: bool = False  # finalize: re-mux only, skip 7c compression
    ref_audio: bool | None = None  # prompts/video: song segments as reference audio (None = season config)
    use_lyrics: bool = True  # prompts: feed extracted lyrics as cues; False = ignore them
    ref_vocals: bool = True  # prompts/video: vocals stem as reference audio for lip-sync
    tags: str = ""  # caption: verbatim hashtags instead of auto-generated
    # (dlss options live in the season config, not the run request)


class QueueAddRequest(BaseModel):
    """One work unit added to the global queue (account+season+workflow+options)."""

    account: str = Field(pattern=r"^[a-z0-9_-]+$")
    season: str = Field(pattern=r"^[a-z0-9_-]+$")
    options: RunRequest


class QueueItem(BaseModel):
    """A unit pending/processed by the global queue (in-memory, lost on restart)."""

    id: str
    account: str
    season: str
    workflow: str
    # pending | running | succeeded | failed
    status: str
    error: str = ""
    # informational outcome note (e.g. "reused": every step was already done)
    note: str = ""
    run_id: str = ""


class RunProgress(BaseModel):
    """Structured progress of an in-flight workflow run (app/progress.py)."""

    done: int
    total: int
    label: str = ""
    # intra-step fraction (0..1) of the current step when the tool reports it
    # (tela serve jobs expose a live 0..100 percentage); absent/0 = no detail
    detail: float = 0.0
    # the step the detail fraction belongs to (e.g. the episode being rendered);
    # empty when the run reports no intra-step progress
    step: str = ""


class RunStatus(BaseModel):
    id: str
    workflow: str
    account: str
    season: str
    status: str
    started_at: str = ""
    finished_at: str = ""
    error: str = ""
    # informational outcome note (e.g. "reused": every step was already done)
    note: str = ""
    log_exists: bool = False  # per-run log file written under <root>/runs/
    progress: RunProgress | None = None  # latest reported step (absent when none)


class EpisodeStatus(BaseModel):
    id: str
    start: float
    end: float
    prompt_exists: bool = False
    caption_exists: bool = False
    # the enhanced raw render exists and its dlss sidecar is fresh
    dlss_exists: bool = False
    video: dict[str, Any] | None = None


class SeasonStatus(BaseModel):
    """Aggregated season status (PLAN-5 aggregated /status endpoint)."""

    account: str
    season: str
    config_exists: bool
    analysis_exists: bool
    madmom_exists: bool = False
    asr_exists: bool = False
    # story mode (docs/PLAN-9.md): the whole UI branches on this
    mode: str = "audio"
    story_total_duration: float = 0.0
    episode_duration: float = 0.0  # the UI derives the init step from these
    episode_count: int = 0  # the stored plan count (the init tab edits it)
    episodes: list[EpisodeStatus] = Field(default_factory=list)
    image_analysis: dict[str, bool] = Field(default_factory=dict)
    images: list[dict[str, Any]] = Field(default_factory=list)
    captions_exist: bool = False
    guides_exist: bool = False  # season bible + every episode guideline on disk
    prompts_exist: bool = False
    videos: list[dict[str, Any]] = Field(default_factory=list)
    runs: list[RunStatus] = Field(default_factory=list)
    # the season's dlss operation chain (n/f/s in run order; "" disables):
    # the pipeline renders the dlss stage lines from it, not a fixed guess
    dlss_ops: str = "nsf"


class HealthResponse(BaseModel):
    status: str = "ok"
    llm_reachable: bool = False
    # the server's startup `--all` default for hidden (`_`-prefixed) projects:
    # the topbar filter toggle starts pressed with this value; each listing
    # request can override it per-request via its show_all query parameter
    show_hidden: bool = False


class MessageResponse(BaseModel):
    message: str


class SeasonConfigRequest(BaseModel):
    """Editable season config fields (PLAN-UI phase 2)."""

    # all optional: the UI editors PUT only the keys they own, and the
    # handler updates exactly the fields present in the body
    provider: str | None = Field(default=None, min_length=1, max_length=100)
    provider_model: str | None = Field(default=None, min_length=1, max_length=100)
    resolution: str | None = Field(default=None, min_length=1, max_length=50)
    aspect_ratio: str | None = Field(default=None, min_length=1, max_length=20)
    # video render backend (docs/PLAN-10.md); omitted keys stay untouched
    video_backend: Literal["online", "local"] | None = None
    # local backend sub-mode: serve (daemon) | render (per-episode)
    tela_mode: Literal["serve", "render"] | None = None
    # tela local-render knobs (app/tela.py consumes them)
    tela_models_dir: str | None = Field(default=None, max_length=500)
    tela_checkpoint: str | None = Field(default=None, max_length=500)
    tela_lora: str | None = Field(default=None, max_length=500)
    tela_width: Annotated[int, Field(ge=64, le=8192)] | None = None
    tela_height: Annotated[int, Field(ge=64, le=8192)] | None = None
    tela_steps: Annotated[int, Field(ge=1, le=64)] | None = None
    tela_spark: bool | None = None
    tela_upscaler: bool | None = None
    tela_extra_args: str | None = Field(default=None, max_length=8000)
    # episode plan: set in the new-project workflow, editable on the init tab
    # (absent keys stay untouched on disk; the merged-view validation keeps
    # the story ceil(total/episode_duration) agreement honest)
    episode_count: Annotated[int, Field(ge=1, le=99)] | None = None
    episode_duration: Annotated[float, Field(gt=0, le=600)] | None = None
    # story seasons: total season length in seconds (the init tab edits it)
    story_total_duration: Annotated[float, Field(ge=0, le=99 * 600)] | None = None
    # story-mode steering (docs/PLAN-9.md); omitted keys stay untouched
    story_tone: str | None = Field(default=None, max_length=500)
    sound_direction: str | None = Field(default=None, max_length=500)
    arc_style: Literal["episodic", "serialized"] | None = None
    prompt_hints: str = Field(default="", max_length=500)
    system_instructions: str = Field(default="", max_length=4000)
    prompt_instructions: str = Field(default="", max_length=4000)
    # guides-workflow tweaks: sampled per episode at guide-generation time
    text_share_min: Annotated[int, Field(ge=0, le=100)] = 40
    text_share_max: Annotated[int, Field(ge=0, le=100)] = 80
    narrative_share_min: Annotated[int, Field(ge=0, le=100)] = 20
    narrative_share_max: Annotated[int, Field(ge=0, le=100)] = 50
    cuts_min: Annotated[int, Field(ge=0, le=10)] = 2
    cuts_max: Annotated[int, Field(ge=0, le=10)] = 6
    character_min: Annotated[int, Field(ge=0, le=100)] = 50
    character_max: Annotated[int, Field(ge=0, le=100)] = 80
    # dlss step (docs/PLAN-7.md); the device comes from the project settings
    dlss_ops: str = Field(default="nsf", pattern=r"^[nfs]{0,3}$")
    dlss_vsr_scale: Annotated[float, Field(ge=1.0, le=4.0)] = 2.0
    dlss_fg_factor: Annotated[int, Field(ge=1, le=8)] = 2
    # NeuralRender knobs (0..2, 1 = the pipeline default)
    dlss_nr_intensity: Annotated[float, Field(ge=0.0, le=2.0)] = 1.0
    dlss_nr_colour: Annotated[float, Field(ge=0.0, le=2.0)] = 1.0
    dlss_nr_local_tone: Annotated[float, Field(ge=0.0, le=2.0)] = 1.0
    dlss_nr_skin_structure: Annotated[float, Field(ge=0.0, le=2.0)] = 1.0
    # watermark (burned into the raw renders by the finalize step)
    watermark_enabled: bool | None = None
    watermark_image: str | None = Field(default=None, max_length=200)
    watermark_position: str | None = Field(
        default=None,
        pattern=r"^(top/left|top/center|top/right|center"
        r"|bottom/left|bottom/center|bottom/right|random)$",
    )
    watermark_scale: Annotated[float, Field(ge=0.02, le=1.0)] | None = None
    watermark_opacity: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    watermark_padding: Annotated[float, Field(ge=0.0, le=0.2)] | None = None


class DefaultsRequest(BaseModel):
    """Project-level defaults edit (project/defaults.json): the subset of
    season-config keys the "set default" actions manage - the new-project
    form's provider/tweaks sections and the dlss/watermark tabs. Every field
    is optional: an omitted key keeps its stored value."""

    provider: str | None = Field(default=None, min_length=1, max_length=100)
    provider_model: str | None = Field(default=None, min_length=1, max_length=100)
    resolution: str | None = Field(default=None, min_length=1, max_length=50)
    aspect_ratio: str | None = Field(default=None, min_length=1, max_length=20)
    video_backend: Literal["online", "local"] | None = None
    tela_mode: Literal["serve", "render"] | None = None
    tela_models_dir: str | None = Field(default=None, max_length=500)
    tela_checkpoint: str | None = Field(default=None, max_length=500)
    tela_lora: str | None = Field(default=None, max_length=500)
    tela_width: Annotated[int, Field(ge=64, le=8192)] | None = None
    tela_height: Annotated[int, Field(ge=64, le=8192)] | None = None
    tela_steps: Annotated[int, Field(ge=1, le=64)] | None = None
    tela_spark: bool | None = None
    tela_upscaler: bool | None = None
    tela_extra_args: str | None = Field(default=None, max_length=8000)
    text_share_min: Annotated[int, Field(ge=0, le=100)] | None = None
    text_share_max: Annotated[int, Field(ge=0, le=100)] | None = None
    narrative_share_min: Annotated[int, Field(ge=0, le=100)] | None = None
    narrative_share_max: Annotated[int, Field(ge=0, le=100)] | None = None
    cuts_min: Annotated[int, Field(ge=0, le=10)] | None = None
    cuts_max: Annotated[int, Field(ge=0, le=10)] | None = None
    character_min: Annotated[int, Field(ge=0, le=100)] | None = None
    character_max: Annotated[int, Field(ge=0, le=100)] | None = None
    dlss_ops: str | None = Field(default=None, pattern=r"^[nfs]{0,3}$")
    dlss_vsr_scale: Annotated[float, Field(ge=1.0, le=4.0)] | None = None
    dlss_fg_factor: Annotated[int, Field(ge=1, le=8)] | None = None
    dlss_nr_intensity: Annotated[float, Field(ge=0.0, le=2.0)] | None = None
    dlss_nr_colour: Annotated[float, Field(ge=0.0, le=2.0)] | None = None
    dlss_nr_local_tone: Annotated[float, Field(ge=0.0, le=2.0)] | None = None
    dlss_nr_skin_structure: Annotated[float, Field(ge=0.0, le=2.0)] | None = None
    watermark_enabled: bool | None = None
    watermark_position: str | None = Field(
        default=None,
        pattern=r"^(top/left|top/center|top/right|center"
        r"|bottom/left|bottom/center|bottom/right|random)$",
    )
    watermark_scale: Annotated[float, Field(ge=0.02, le=1.0)] | None = None
    watermark_opacity: Annotated[float, Field(ge=0.0, le=1.0)] | None = None
    watermark_padding: Annotated[float, Field(ge=0.0, le=0.2)] | None = None


class SettingsRequest(BaseModel):
    """Project-level settings edit: llm + compute + codecs (PLAN-UI phase 2).

    Every field is optional: an omitted field keeps the stored value, so a
    partial PUT never resets fields the caller did not mention.
    """

    model: str | None = Field(default=None, min_length=1, max_length=200)
    base_url: str | None = Field(default=None, min_length=1, max_length=500, pattern=r"^https?://")
    api_key: str | None = Field(default=None, max_length=500)  # stored fallback; env still wins
    device: str | None = Field(default=None, max_length=20)  # shared torch device: "" auto, cuda, cpu
    ffmpeg_path: str | None = Field(default=None, max_length=500)  # "" = resolve from PATH
    codec: str | None = Field(default=None, pattern=r"^(av1|x265|x264)$")
    codec_hw: bool | None = None
    codec_quality: Annotated[int, Field(ge=0, le=10)] | None = None  # config.DEFAULT_CODEC_QUALITY


class UploadResponse(BaseModel):
    """Stored upload: multipart field name + server-relative path."""

    field: str
    path: str
    size: int


class UploadListResponse(BaseModel):
    uploads: list[UploadResponse]


class SeasonCopyRequest(BaseModel):
    """Duplicate a season without re-running the LLM (PLAN-UI phase 7)."""

    target: str = Field(pattern=r"^[a-z0-9_-]+$")
    copy_audio: bool = False
    copy_video: bool = False


class SeasonSummary(BaseModel):
    """One season row of GET /projects/{account}/seasons: the home grid
    renders a mode icon + tint from `mode` without fetching each status."""

    id: str
    mode: str = "audio"
    # the season delivered at least one final video (any mp4 in video/)
    has_final_video: bool = False


class AccountSummary(BaseModel):
    """One row of the aggregate GET /dashboard payload (PLAN-UI phase 7)."""

    account: str
    seasons: int = 0
    episodes_total: int = 0
    videos_done: int = 0
    failed_runs: int = 0
