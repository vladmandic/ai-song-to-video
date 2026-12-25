"""Pydantic request/response models for the REST API (docs/PLAN-5.md step 2).

Hand-synced with the API surface and the web client's api.ts. Kept free of
app/config imports so request validation stays standalone.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

RUN_WORKFLOWS = (
    "madmom",
    "audio",
    "asr",
    "image",
    "guides",
    "prompts",
    "caption",
    "video",
    "finalize",
)
RUN_STATUSES = ("queued", "running", "succeeded", "failed", "lost")


class InitRequest(BaseModel):
    """Workflow 1: create project + season (files referenced server-side)."""

    account: str = Field(default="", pattern=r"^[a-z0-9_-]*$")  # path param wins
    season: str = Field(pattern=r"^[a-z0-9_-]+$")
    audio: str  # path to the source song on the server's filesystem
    image: str  # path to the character image
    style_image: str = ""
    episodes: Annotated[int, Field(ge=1, le=99)] | Literal["auto"] = Field(default=8)
    episode_duration: float = Field(default=15.0, gt=0, le=60)
    provider: str = "pixverse"
    provider_model: str = "v7"
    resolution: str = "1080p"
    aspect_ratio: str = "9:16"
    prompt_hints: str = ""
    system_instructions: str = Field(default="", max_length=4000)
    prompt_instructions: str = Field(default="", max_length=4000)
    character_name: str = Field(default="", max_length=200)
    # prompts-workflow tweaks: sampled per episode at run time
    text_share_min: Annotated[int, Field(ge=0, le=100)] = 40
    text_share_max: Annotated[int, Field(ge=0, le=100)] = 80
    cuts_min: Annotated[int, Field(ge=0, le=10)] = 2
    cuts_max: Annotated[int, Field(ge=0, le=10)] = 6
    character_min: Annotated[int, Field(ge=0, le=100)] = 50
    character_max: Annotated[int, Field(ge=0, le=100)] = 80


class RunRequest(BaseModel):
    """Trigger a workflow run for one season."""

    workflow: Literal[
        "madmom", "audio", "image", "asr", "guides", "prompts", "caption", "video", "finalize"
    ]
    force: bool = False
    episodes: str = ""  # comma filter (prompts/caption/video/finalize)
    preview: bool = False
    device: str = ""  # asr device override
    align: bool = False  # asr alignment pass
    no_compress: bool = False  # finalize: re-mux only, skip 7c compression
    ref_audio: bool | None = (
        None  # prompts/video: song segments as reference audio (None = season config)
    )
    use_lyrics: bool = True  # prompts: feed extracted lyrics as cues; False = ignore them
    ref_vocals: bool = True  # prompts/video: vocals stem as reference audio for lip-sync
    tags: str = ""  # caption: verbatim hashtags instead of auto-generated


class RunProgress(BaseModel):
    """Structured progress of an in-flight workflow run (app/progress.py)."""

    done: int
    total: int
    label: str = ""


class RunStatus(BaseModel):
    id: str
    workflow: str
    account: str
    season: str
    status: str
    started_at: str = ""
    finished_at: str = ""
    error: str = ""
    log_exists: bool = False  # per-run log file written under <root>/runs/
    progress: RunProgress | None = None  # latest reported step (absent when none)


class EpisodeStatus(BaseModel):
    id: str
    start: float
    end: float
    prompt_exists: bool = False
    caption_exists: bool = False
    video: dict[str, Any] | None = None


class SeasonStatus(BaseModel):
    """Aggregated season status (PLAN-5 aggregated /status endpoint)."""

    account: str
    season: str
    config_exists: bool
    analysis_exists: bool
    madmom_exists: bool = False
    asr_exists: bool = False
    episodes: list[EpisodeStatus] = Field(default_factory=list)
    image_analysis: dict[str, bool] = Field(default_factory=dict)
    images: list[dict[str, Any]] = Field(default_factory=list)
    captions_exist: bool = False
    guides_exist: bool = False  # season bible + every episode guideline on disk
    prompts_exist: bool = False
    videos: list[dict[str, Any]] = Field(default_factory=list)
    runs: list[RunStatus] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str = "ok"
    llm_reachable: bool = False


class MessageResponse(BaseModel):
    message: str


class SeasonConfigRequest(BaseModel):
    """Editable season config fields (PLAN-UI phase 2)."""

    provider: str = Field(min_length=1, max_length=100)
    provider_model: str = Field(min_length=1, max_length=100)
    resolution: str = Field(min_length=1, max_length=50)
    aspect_ratio: str = Field(min_length=1, max_length=20)
    # episode plan is set once in the new-project workflow; the config edits
    # may omit them (absent keys stay untouched on disk)
    episode_count: Annotated[int, Field(ge=1, le=99)] | None = None
    episode_duration: Annotated[float, Field(gt=0, le=60)] | None = None
    prompt_hints: str = Field(default="", max_length=500)
    system_instructions: str = Field(default="", max_length=4000)
    prompt_instructions: str = Field(default="", max_length=4000)
    # guides-workflow tweaks: sampled per episode at guide-generation time
    text_share_min: Annotated[int, Field(ge=0, le=100)] = 40
    text_share_max: Annotated[int, Field(ge=0, le=100)] = 80
    cuts_min: Annotated[int, Field(ge=0, le=10)] = 2
    cuts_max: Annotated[int, Field(ge=0, le=10)] = 6
    character_min: Annotated[int, Field(ge=0, le=100)] = 50
    character_max: Annotated[int, Field(ge=0, le=100)] = 80


class SettingsRequest(BaseModel):
    """Project-level settings edit: llm + compute + codecs (PLAN-UI phase 2)."""

    model: str = Field(min_length=1, max_length=200)
    base_url: str = Field(min_length=1, max_length=500, pattern=r"^https?://")
    api_key: str = Field(default="", max_length=500)  # stored fallback; env still wins
    asr_device: str = Field(default="", max_length=20)  # torch device: "" auto, cuda, cpu
    ffmpeg_path: str = Field(default="", max_length=500)  # "" = resolve from PATH
    codec: str = Field(default="av1", pattern=r"^(av1|x265|x264)$")
    codec_hw: bool = True
    codec_quality: Annotated[int, Field(ge=0, le=10)] = 5  # config.DEFAULT_CODEC_QUALITY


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


class AccountSummary(BaseModel):
    """One row of the aggregate GET /dashboard payload (PLAN-UI phase 7)."""

    account: str
    seasons: int = 0
    episodes_total: int = 0
    videos_done: int = 0
    failed_runs: int = 0
