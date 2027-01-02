"""Config model for project, account, and season levels (docs/PLAN-1.md phase B).

Three config.json files are managed here:

- `project/config.json` - main config (llm endpoint, model, api key, shared
  torch device, ffmpeg path, 7c codec settings; also a stored llm api-key
  fallback)
- `project/<account>/config.json` - account config
- `project/<account>/<season>/config.json` - season config

All files carry `"version": 1`; loading validates the version. Provider API
keys are env-only: season configs store provider references, never secrets.
The llm key may additionally be stored in the project config as a fallback -
the `SOCIALS_LLM_API_KEY` env var still wins at read time.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.logger import set_project

CONFIG_VERSION = 1
# workflow exit codes: 0 = did work, EXIT_REUSED = everything was already done
# (nothing generated - the server records the run as succeeded with a
# "reused" note), anything else = failed. Partial reuse still counts as work.
EXIT_REUSED = 2
DEFAULT_PROJECT_ROOT = "project"
DEFAULT_LLM_BASE_URL = "http://localhost:8080"
# secret VALUE fallback; the env var NAME default lives in DEFAULT_LLM_API_KEY_ENV
DEFAULT_LLM_API_KEY = "test"
DEFAULT_LLM_API_KEY_ENV = "SOCIALS_LLM_API_KEY"
DEFAULT_LLM_MODEL = "local-model"
# shared torch device for the local-GPU workflows (asr, dlss);
# empty = auto-detect (cuda when available, else cpu)
DEFAULT_DEVICE = ""
DEFAULT_FFMPEG_PATH = ""  # empty = resolve ffmpeg/ffprobe from PATH
# 7c compression: codec family, hardware preference, and one quality slider the
# ffmpeg layer maps onto encoder-specific rates
DEFAULT_CODEC_NAME = "av1"  # av1 | x265 | x264
DEFAULT_CODEC_HW = True  # hardware encoder first, software as fallback
DEFAULT_CODEC_QUALITY = 5  # 0-10; 5 keeps the pre-slider AV1 default
# dlss step (docs/PLAN-7.md): operation chain + the knobs the UI exposes;
# every other dlss flag keeps its module default and stays CLI-only
DEFAULT_DLSS_OPS = "nsf"  # n=NeuralRender, f=FrameGen, s=SuperRes; "" disables
DEFAULT_DLSS_VSR_SCALE = 2.0  # SuperRes upscale factor
DEFAULT_DLSS_FG_FACTOR = 2  # FrameGen interpolation multiplier
DEFAULT_DLSS_NR_KNOB = 1.0  # NeuralRender intensity/colour/tone/structure
# watermark (burned into the raw renders by the finalize step): position is
# one of the 9 resolve_xy positions of the sdnext reference, scale is the
# fraction of the render width the watermark may occupy, opacity 0..1
WATERMARK_POSITIONS = (
    "top/left",
    "top/center",
    "top/right",
    "center",
    "bottom/left",
    "bottom/center",
    "bottom/right",
    "random",
)
DEFAULT_WATERMARK_ENABLED = False
DEFAULT_WATERMARK_SCALE = 0.1
DEFAULT_WATERMARK_OPACITY = 0.5
DEFAULT_WATERMARK_PADDING = 0.0

DEFAULT_PROVIDER = "pixverse"
DEFAULT_PROVIDER_MODEL = "v7"
DEFAULT_RESOLUTION = "1080p"
DEFAULT_ASPECT_RATIO = "9:16"
# video backend (docs/PLAN-10.md): "online" renders through the client
# submodule's provider API (the default); "local" runs the `tela` binary
# directly on this machine (app/tela.py)
VIDEO_BACKENDS = ("online", "local")
DEFAULT_VIDEO_BACKEND = "online"
VIDEO_BACKEND_LOCAL = "local"  # the only backend that bypasses the provider API
# local-backend sub-modes (app/tela.py): "serve" boots a `tela serve` daemon
# once per run and submits every episode to it; "render" runs `tela render`
# directly for each episode
TELA_MODES = ("serve", "render")
DEFAULT_TELA_MODE = "serve"
# tela local-render knobs the UI exposes; every fixed pipeline flag lives in
# app/tela.py, the editable extras in `tela_extra_args`
DEFAULT_TELA_MODELS_DIR = "/mnt/models/tela"
DEFAULT_TELA_CHECKPOINT = "minimax-h3_singularity_ref2va_v3_pruned_int8.safetensors"
DEFAULT_TELA_LORA = "dmad_minimax_h3_4step_lora_critic_comfyui.safetensors:0.8:fold"
DEFAULT_TELA_WIDTH = 1024
DEFAULT_TELA_HEIGHT = 768
DEFAULT_TELA_STEPS = 8
# prompts-workflow tweaks: per-episode ranges the prompts workflow samples one
# random value from for every episode (min <= max; both ends inclusive)
DEFAULT_TEXT_SHARE_RANGE = (40, 80)  # percent of lyric cues -> lyrics on-screen text
DEFAULT_NARRATIVE_SHARE_RANGE = (20, 50)  # percent of beats -> narrative caption text
DEFAULT_CUTS_RANGE = (2, 6)  # camera cuts (seams) per episode
DEFAULT_CHARACTER_RANGE = (50, 80)  # percent of sequences featuring @character

# season modes (docs/PLAN-9.md): audio seasons are song-driven; story seasons
# are text-driven (no input audio) and derive their episode plan from a total
# duration. The mode is chosen at creation and locked for the season's life.
SEASON_MODES = ("audio", "story")
# story-mode narrative scaffolding for the guides workflow: episodic = each
# episode self-contained, serialized = the prior hook resumes + a new hook
ARC_STYLES = ("episodic", "serialized")

NAME_RE = re.compile(r"^[a-z0-9_-]+$")
# season ids are free-form names (not just s01-s99): any filesystem/dir-safe
# lowercase name, e.g. "s01", "full", "dancer-full". They appear inside file
# names (<season>-<episode>.txt), so the account name charset applies.
SEASON_RE = NAME_RE
EPISODE_RE = re.compile(r"^e(0[1-9]|[1-9][0-9])$")


class ConfigError(Exception):
    """Raised when a config file or identifier is invalid."""


def validate_name(name: str, kind: str = "name") -> str:
    """Validate an account/file name against [a-z0-9_-]+ and return it."""
    if not NAME_RE.match(name):
        msg = f"invalid {kind} '{name}': must match {NAME_RE.pattern}"
        raise ConfigError(msg)
    return name


def validate_season(season: str) -> str:
    """Validate a season id and return it; any [a-z0-9_-]+ name (e.g. s01, full)."""
    if not SEASON_RE.match(season):
        msg = f"invalid season '{season}': must match {SEASON_RE.pattern} (e.g. s01, full)"
        raise ConfigError(msg)
    return season


def validate_episode(episode: str) -> str:
    """Validate an episode id (e01-e99) and return it."""
    if not EPISODE_RE.match(episode):
        msg = f"invalid episode '{episode}': expected e01-e99 (e.g. e01)"
        raise ConfigError(msg)
    return episode


def episode_id(index: int) -> str:
    """Format a 1-based episode index as an eNN episode id."""
    if not 1 <= index <= 99:
        msg = f"episode index {index} out of range 1..99"
        raise ConfigError(msg)
    return f"e{index:02d}"


def _check_version(data: dict[str, Any], path: Path) -> None:
    version = data.get("version")
    if version != CONFIG_VERSION:
        msg = f"{path}: unsupported config version {version!r} (expected {CONFIG_VERSION})"
        raise ConfigError(msg)


def load_json(path: Path) -> dict[str, Any]:
    """Load a JSON dict from disk, failing clearly when absent/invalid."""
    if not path.is_file():
        msg = f"config file not found: {path}"
        raise ConfigError(msg)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"invalid JSON in {path}: {exc}"
        raise ConfigError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{path}: expected a JSON object"
        raise ConfigError(msg)
    return data


def save_json(path: Path, data: dict[str, Any]) -> None:
    """Write a JSON dict to disk atomically (parent must exist)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # unique scratch name: concurrent writers (e.g. registry saves from worker
    # threads) must never interleave their bytes into one shared ".tmp"
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class CodecConfig:
    """7c compression settings (project/config.json `codecs`).

    `quality` is the one slider the user sets; app/ffmpeg maps it onto the
    encoder-specific rate for whichever encoder the settings resolve to.
    """

    codec: str = DEFAULT_CODEC_NAME
    hw: bool = DEFAULT_CODEC_HW
    quality: int = DEFAULT_CODEC_QUALITY

    def validate(self) -> None:
        """Fail early on wrong values instead of a cryptic ffmpeg error later."""
        if self.codec not in ("av1", "x265", "x264"):
            msg = f"codec {self.codec!r}: expected av1, x265 or x264"
            raise ConfigError(msg)
        if not isinstance(self.hw, bool):
            msg = f"'hw' must be a boolean, got {type(self.hw).__name__}"
            raise ConfigError(msg)
        if isinstance(self.quality, bool) or not isinstance(self.quality, int):
            msg = f"codec quality {self.quality!r}: expected an integer 0-10"
            raise ConfigError(msg)
        if not 0 <= self.quality <= 10:
            msg = f"codec quality {self.quality!r}: expected an integer 0-10"
            raise ConfigError(msg)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(data: dict[str, Any], path: Path | None = None) -> CodecConfig:
        """Load a codecs block; unknown/mistyped fields fail with `path` named."""
        known = {f.name for f in fields(CodecConfig)}
        extra = {k: v for k, v in data.items() if k in known}
        cfg = CodecConfig(**extra)
        for name, ok in (("codec", str), ("hw", bool), ("quality", int)):
            if name in extra and not isinstance(extra[name], ok):
                msg = f"'{name}' must be a {ok.__name__}, got {type(extra[name]).__name__}"
                raise ConfigError(f"{path}: {msg}" if path else msg)
        cfg.validate()
        return cfg


@dataclass
class LlmConfig:
    """OpenAI-compatible LLM settings; the api key resolves env-first."""

    model: str = DEFAULT_LLM_MODEL
    base_url: str = DEFAULT_LLM_BASE_URL
    api_key_fallback: str = ""  # stored key; the env var below still wins
    api_key_env: str = DEFAULT_LLM_API_KEY_ENV

    @property
    def api_key(self) -> str:
        # stored key is a fallback: an env var (any non-empty value) wins, and
        # an empty-string env var counts as unset, like the other SOCIALS_LLM_* vars
        return os.environ.get(self.api_key_env) or self.api_key_fallback or DEFAULT_LLM_API_KEY

    def apply_env_overrides(self) -> LlmConfig:
        """Env vars override file settings: SOCIALS_LLM_* (docs/PLAN-1.md)."""
        base_url = os.environ.get("SOCIALS_LLM_BASE_URL")
        model = os.environ.get("SOCIALS_LLM_MODEL")
        return LlmConfig(
            model=model or self.model,
            base_url=base_url or self.base_url,
            api_key_fallback=self.api_key_fallback,
            api_key_env=self.api_key_env,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(data: dict[str, Any], path: Path | None = None) -> LlmConfig:
        """Load an llm block; unknown fields are dropped, mistyped ones fail.

        Without the type check a hand-edited `"base_url": 8080` sails through
        and blows up much later inside urlsplit(), far from the offending file.
        """
        known = {f.name for f in fields(LlmConfig)}
        extra = {k: v for k, v in data.items() if k in known}
        for name, value in extra.items():
            if not isinstance(value, str):
                msg = f"'{name}' must be a str, got {type(value).__name__}"
                raise ConfigError(f"{path}: {msg}" if path else msg)
        return LlmConfig(**extra)


@dataclass
class ProjectConfig:
    """project/config.json."""

    version: int = CONFIG_VERSION
    llm: LlmConfig = field(default_factory=LlmConfig)
    device: str = DEFAULT_DEVICE  # shared torch device (asr + dlss workflows)
    ffmpeg_path: str = DEFAULT_FFMPEG_PATH  # manual ffmpeg/ffprobe binary override
    codecs: CodecConfig = field(default_factory=CodecConfig)
    path: Path | None = None

    @property
    def config_path(self) -> Path | None:
        return self.path

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "llm": self.llm.to_dict(),
            "device": self.device,
            "ffmpeg_path": self.ffmpeg_path,
            "codecs": self.codecs.to_dict(),
        }


@dataclass
class AccountConfig:
    """project/<account>/config.json."""

    account: str = ""
    version: int = CONFIG_VERSION
    path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "account": self.account}


@dataclass
class SeasonConfig:
    """project/<account>/<season>/config.json."""

    account: str = ""
    season: str = ""
    version: int = CONFIG_VERSION
    provider: str = DEFAULT_PROVIDER
    provider_model: str = DEFAULT_PROVIDER_MODEL
    resolution: str = DEFAULT_RESOLUTION
    aspect_ratio: str = DEFAULT_ASPECT_RATIO
    # video render backend (docs/PLAN-10.md): online = client submodule
    # provider API; local = the tela binary on this machine
    video_backend: str = DEFAULT_VIDEO_BACKEND
    # local backend sub-mode: serve (tela serve daemon) | render (tela render)
    tela_mode: str = DEFAULT_TELA_MODE
    # tela local-render knobs (app/tela.py assembles the command from these)
    tela_models_dir: str = DEFAULT_TELA_MODELS_DIR
    tela_checkpoint: str = DEFAULT_TELA_CHECKPOINT
    tela_lora: str = DEFAULT_TELA_LORA
    tela_width: int = DEFAULT_TELA_WIDTH
    tela_height: int = DEFAULT_TELA_HEIGHT
    tela_steps: int = DEFAULT_TELA_STEPS
    tela_spark: bool = True
    tela_upscaler: bool = False
    tela_extra_args: str = ""  # extra `tela render` flags, appended verbatim
    episode_count: int = 8
    episode_duration: float = 15.0
    auto_episodes: bool = False  # init --episodes auto: tile the whole track start to end
    # story mode (docs/PLAN-9.md): text-driven seasons without an input song;
    # episode_count is derived as ceil(story_total_duration / episode_duration)
    mode: str = "audio"  # audio | story (SEASON_MODES); locked at creation
    story_total_duration: float = 0.0  # story seasons: the season's total length in seconds
    story_tone: str = ""  # season story/genre tone (both modes); steers guides/prompts
    sound_direction: str = ""  # story seasons: desired provider-audio score/sfx direction
    arc_style: str = "episodic"  # story seasons: episodic | serialized beat scaffolding
    ref_audio: bool = False  # legacy: run options decide now; kept for old config.json files
    prompt_hints: str = ""  # season/story hints for the prompts and captions workflows
    character_name: str = ""  # manual character name; empty = LLM invents one
    system_instructions: str = ""  # prompts workflow: appended to every system prompt
    prompt_instructions: str = ""  # prompts workflow: appended to every user prompt
    # prompts-workflow tweaks: one random value per range is sampled for each
    # episode at run time (0-100 percent of cues; 0-10 camera cuts/seams)
    text_share_min: int = DEFAULT_TEXT_SHARE_RANGE[0]
    text_share_max: int = DEFAULT_TEXT_SHARE_RANGE[1]
    narrative_share_min: int = DEFAULT_NARRATIVE_SHARE_RANGE[0]
    narrative_share_max: int = DEFAULT_NARRATIVE_SHARE_RANGE[1]
    cuts_min: int = DEFAULT_CUTS_RANGE[0]
    cuts_max: int = DEFAULT_CUTS_RANGE[1]
    character_min: int = DEFAULT_CHARACTER_RANGE[0]
    character_max: int = DEFAULT_CHARACTER_RANGE[1]
    # dlss step (docs/PLAN-7.md): which operations run + the knobs the UI
    # exposes; the device comes from the project config `device` field
    dlss_ops: str = DEFAULT_DLSS_OPS  # subset of "nfs"; "" disables the step
    dlss_vsr_scale: float = DEFAULT_DLSS_VSR_SCALE  # SuperRes upscale factor
    dlss_fg_factor: int = DEFAULT_DLSS_FG_FACTOR  # FrameGen multiplier
    # dlss NeuralRender knobs: 0..2 with 1 = the pipeline default (the UI
    # exposes range sliders; hand-edited configs get the same validation)
    dlss_nr_intensity: float = DEFAULT_DLSS_NR_KNOB
    dlss_nr_colour: float = DEFAULT_DLSS_NR_KNOB
    dlss_nr_local_tone: float = DEFAULT_DLSS_NR_KNOB
    dlss_nr_skin_structure: float = DEFAULT_DLSS_NR_KNOB
    # watermark burned into the raw renders by the finalize step
    watermark_enabled: bool = DEFAULT_WATERMARK_ENABLED
    watermark_image: str = ""  # path relative to the season dir
    watermark_position: str = "bottom/right"  # resolve_xy position name
    watermark_scale: float = DEFAULT_WATERMARK_SCALE  # fraction of width
    watermark_opacity: float = DEFAULT_WATERMARK_OPACITY
    watermark_padding: float = DEFAULT_WATERMARK_PADDING  # edge inset fraction
    song: str = ""
    song_file: str = ""
    video_file: str = ""  # source video in audio/ when the season started from --video
    path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("path", None)
        return data


def load_project_config(root: Path) -> ProjectConfig:
    path = root / "config.json"
    data = load_json(path)
    _check_version(data, path)
    llm = LlmConfig.from_dict(data.get("llm", {})).apply_env_overrides()
    # renamed from asr_device (docs/PLAN-7.md): the legacy key and the
    # SOCIALS_ASR_DEVICE env var still resolve so old configs keep working
    device = os.environ.get("SOCIALS_DEVICE") or os.environ.get("SOCIALS_ASR_DEVICE") or str(data.get("device") or data.get("asr_device", ""))
    ffmpeg_path = os.environ.get("SOCIALS_FFMPEG_PATH") or str(data.get("ffmpeg_path", ""))
    codecs = CodecConfig.from_dict(data.get("codecs", {}), path)
    return ProjectConfig(
        version=CONFIG_VERSION,
        llm=llm,
        device=device,
        ffmpeg_path=ffmpeg_path,
        codecs=codecs,
        path=path,
    )


def load_account_config(root: Path, account: str) -> AccountConfig:
    path = root / account / "config.json"
    data = load_json(path)
    _check_version(data, path)
    return AccountConfig(account=account, version=CONFIG_VERSION, path=path)


def load_season_config(root: Path, account: str, season: str) -> SeasonConfig:
    # both identifiers reach path construction from CLI args / URL params:
    # validating here covers every workflow and server call site at once
    validate_name(account, "account")
    validate_season(season)
    # everything logged from here on belongs to this project: the label rides
    # on every record via the logger's ProjectFilter, so episode lines always
    # say which project they belong to
    set_project(f"{account}/{season}")
    path = root / account / season / "config.json"
    data = load_json(path)
    _check_version(data, path)
    reserved = {"account", "season", "version", "path"}
    known = {f.name for f in fields(SeasonConfig)}
    extra = {k: v for k, v in data.items() if k in known and k not in reserved}
    if "prompt_hints" not in extra and isinstance(data.get("theme"), str):
        extra["prompt_hints"] = data["theme"]  # pre-rename config.json compat
    # the project-level defaults fill every defaults-managed key this season
    # config does not set (hand-edited configs, future keys); the season's own
    # values always win over defaults.json, which wins over the hardcoded ones
    extra = {**default_season_values(root), **extra}
    _validate_season_fields(path, extra)
    return SeasonConfig(
        account=account,
        season=season,
        version=CONFIG_VERSION,
        path=path,
        **extra,
    )


# ---------------------------------------------------------------------------
# project-level defaults (project/defaults.json): the "set default" targets of
# the new-project form's provider/tweaks sections and the dlss/watermark tabs.
# Merge order for every season config: hardcoded DEFAULT_* < defaults.json <
# the season config on disk. Keys are filtered to DEFAULTS_KEYS on read/write.
# ---------------------------------------------------------------------------

PROVIDER_DEFAULT_KEYS = (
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
)
TWEAKS_DEFAULT_KEYS = (
    "text_share_min",
    "text_share_max",
    "narrative_share_min",
    "narrative_share_max",
    "cuts_min",
    "cuts_max",
    "character_min",
    "character_max",
)
DLSS_DEFAULT_KEYS = (
    "dlss_ops",
    "dlss_vsr_scale",
    "dlss_fg_factor",
    "dlss_nr_intensity",
    "dlss_nr_colour",
    "dlss_nr_local_tone",
    "dlss_nr_skin_structure",
)
# the watermark IMAGE stays per-season (its file lives in the season's image/
# dir); only the burn placement options are defaults-managed
WATERMARK_DEFAULT_KEYS = (
    "watermark_enabled",
    "watermark_position",
    "watermark_scale",
    "watermark_opacity",
    "watermark_padding",
)
DEFAULTS_KEYS = PROVIDER_DEFAULT_KEYS + TWEAKS_DEFAULT_KEYS + DLSS_DEFAULT_KEYS + WATERMARK_DEFAULT_KEYS


def defaults_path(root: Path) -> Path:
    return root / "defaults.json"


def load_defaults(root: Path) -> dict[str, Any]:
    """Stored defaults.json overrides (empty when absent); wrong keys dropped."""
    path = defaults_path(root)
    if not path.is_file():
        return {}
    data = load_json(path)
    return {k: v for k, v in data.items() if k in DEFAULTS_KEYS}


def default_season_values(root: Path) -> dict[str, Any]:
    """Effective defaults for every defaults-managed key: the hardcoded
    SeasonConfig values with the stored defaults.json overrides on top."""
    base = asdict(SeasonConfig())
    values = {key: base[key] for key in DEFAULTS_KEYS}
    values.update(load_defaults(root))
    return values


def save_defaults(root: Path, updates: dict[str, Any]) -> None:
    """Merge updates into defaults.json (atomic); unknown keys are dropped."""
    path = defaults_path(root)
    data = load_json(path) if path.is_file() else {}
    data.update({k: v for k, v in updates.items() if k in DEFAULTS_KEYS})
    save_json(path, data)


def _validate_season_fields(path: Path, extra: dict[str, Any]) -> None:
    """Fail early on wrong-typed known fields instead of cryptic late errors."""
    for field_name in ("episode_count", "episode_duration"):
        value = extra.get(field_name)
        if isinstance(value, bool):
            msg = f"{path}: '{field_name}' must be a number, got bool"
            raise ConfigError(msg)
        if field_name in extra and not isinstance(value, (int, float)):
            expected = "int" if field_name == "episode_count" else "number"
            found = type(value).__name__
            msg = f"{path}: '{field_name}' must be {expected}, got {found}"
            raise ConfigError(msg)
    # ranges: file loads and hand-edited configs never pass pydantic, so an
    # out-of-band 0 / negative / fractional value must fail here instead of
    # crashing workflows later (range(x) on a float, ZeroDivisionError, ...)
    count = extra.get("episode_count")
    if count is not None:
        if isinstance(count, float) and not count.is_integer():
            msg = f"{path}: 'episode_count' must be a whole number, got {count!r}"
            raise ConfigError(msg)
        if not 1 <= int(count) <= 99:
            msg = f"{path}: 'episode_count' {count!r} outside 1..99"
            raise ConfigError(msg)
        # hand-edited JSON "8.0" must not leak a float into typed workflows
        # (prompt-count comparisons, slicing, formatted error messages)
        extra["episode_count"] = int(count)
    duration = extra.get("episode_duration")
    if duration is not None:
        if isinstance(duration, float) and math.isnan(duration):
            msg = f"{path}: 'episode_duration' must be a number, got NaN"
            raise ConfigError(msg)
        if not 0 < float(duration) <= 600:
            msg = f"{path}: 'episode_duration' {duration!r} outside (0, 600]"
            raise ConfigError(msg)
    for name in (
        "provider",
        "provider_model",
        "resolution",
        "aspect_ratio",
        "prompt_hints",
        "character_name",
        "system_instructions",
        "prompt_instructions",
        "story_tone",
        "sound_direction",
    ):
        if name in extra and not isinstance(extra[name], str):
            msg = f"{path}: '{name}' must be a string, got {type(extra[name]).__name__}"
            raise ConfigError(msg)
    if "auto_episodes" in extra and not isinstance(extra["auto_episodes"], bool):
        value = type(extra["auto_episodes"]).__name__
        msg = f"{path}: 'auto_episodes' must be a boolean, got {value}"
        raise ConfigError(msg)
    if "ref_audio" in extra and not isinstance(extra["ref_audio"], bool):
        value = type(extra["ref_audio"]).__name__
        msg = f"{path}: 'ref_audio' must be a boolean, got {value}"
        raise ConfigError(msg)
    # story-mode fields (docs/PLAN-9.md): mode membership, arc-style membership,
    # and the derived episode count must agree with total/episode duration
    mode = extra.get("mode")
    if mode is not None and (not isinstance(mode, str) or mode not in SEASON_MODES):
        msg = f"{path}: 'mode' {mode!r}: expected one of {SEASON_MODES}"
        raise ConfigError(msg)
    arc_style = extra.get("arc_style")
    if arc_style is not None and (not isinstance(arc_style, str) or arc_style not in ARC_STYLES):
        msg = f"{path}: 'arc_style' {arc_style!r}: expected one of {ARC_STYLES}"
        raise ConfigError(msg)
    total = extra.get("story_total_duration")
    if total is None and extra.get("mode") == "story":
        # a story season without a real total can never tile its episode plan;
        # fail at load instead of failing an opaque re-tile run much later
        msg = f"{path}: story season requires 'story_total_duration' > 0"
        raise ConfigError(msg)
    if total is not None:
        if isinstance(total, bool) or not isinstance(total, (int, float)):
            msg = f"{path}: 'story_total_duration' must be a number, got {total!r}"
            raise ConfigError(msg)
        if math.isnan(float(total)):
            msg = f"{path}: 'story_total_duration' must be a number, got NaN"
            raise ConfigError(msg)
        # 0 = unset and always stored for audio seasons (to_dict writes every
        # field), so only a story season demands a real duration
        if not 0 <= float(total) <= 99 * 600:
            msg = f"{path}: 'story_total_duration' {total!r} outside 0..{99 * 600}"
            raise ConfigError(msg)
        extra["story_total_duration"] = float(total)
        if extra.get("mode") == "story" and float(total) <= 0:
            msg = f"{path}: story seasons require 'story_total_duration' > 0"
            raise ConfigError(msg)
        dur = extra.get("episode_duration")
        if float(total) > 0 and isinstance(dur, (int, float)) and float(dur) > 0:
            derived = math.ceil(float(total) / float(dur))
            if derived > 99:
                msg = f"{path}: story total {total!r}s / episode {dur!r}s derives {derived} episodes (> 99)"
                raise ConfigError(msg)
            count = extra.get("episode_count")
            if count is not None and int(count) != derived:
                msg = f"{path}: story mode: 'episode_count' {count!r} != ceil(total/episode_duration) = {derived}"
                raise ConfigError(msg)
    # tweak ranges: whole numbers, inside their bounds, min <= max
    ranges = (
        ("text_share_min", 100),
        ("text_share_max", 100),
        ("narrative_share_min", 100),
        ("narrative_share_max", 100),
        ("cuts_min", 10),
        ("cuts_max", 10),
        ("character_min", 100),
        ("character_max", 100),
    )
    for name, hi in ranges:
        value = extra.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            msg = f"{path}: '{name}' must be a whole number, got {value!r}"
            raise ConfigError(msg)
        if not 0 <= value <= hi:
            msg = f"{path}: '{name}' {value!r} outside 0..{hi}"
            raise ConfigError(msg)
    for lo_name, hi_name in (
        ("text_share_min", "text_share_max"),
        ("narrative_share_min", "narrative_share_max"),
        ("cuts_min", "cuts_max"),
        ("character_min", "character_max"),
    ):
        lo, hi = extra.get(lo_name), extra.get(hi_name)
        if isinstance(lo, int) and isinstance(hi, int) and lo > hi:
            msg = f"{path}: '{lo_name}' {lo} > '{hi_name}' {hi}"
            raise ConfigError(msg)
    for name in ("song", "song_file", "video_file"):
        if name in extra and not isinstance(extra[name], str):
            msg = f"{path}: '{name}' must be a string, got {type(extra[name]).__name__}"
            raise ConfigError(msg)
    # dlss step fields (docs/PLAN-7.md): hand-edited configs get the same
    # early validation as every other season field
    ops = extra.get("dlss_ops")
    if ops is not None:
        if not isinstance(ops, str):
            msg = f"{path}: 'dlss_ops' must be a string, got {type(ops).__name__}"
            raise ConfigError(msg)
        if len(set(ops)) != len(ops) or any(c not in "nfs" for c in ops):
            msg = f"{path}: 'dlss_ops' {ops!r}: any combination of n/f/s without repeats"
            raise ConfigError(msg)
    scale = extra.get("dlss_vsr_scale")
    if scale is not None:
        if isinstance(scale, bool) or not isinstance(scale, (int, float)):
            msg = f"{path}: 'dlss_vsr_scale' must be a number, got {scale!r}"
            raise ConfigError(msg)
        if not 1.0 <= float(scale) <= 4.0:
            msg = f"{path}: 'dlss_vsr_scale' {scale!r} outside 1.0..4.0"
            raise ConfigError(msg)
        extra["dlss_vsr_scale"] = float(scale)
    factor = extra.get("dlss_fg_factor")
    if factor is not None:
        if isinstance(factor, bool) or not isinstance(factor, int):
            msg = f"{path}: 'dlss_fg_factor' must be a whole number, got {factor!r}"
            raise ConfigError(msg)
        if not 1 <= factor <= 8:
            msg = f"{path}: 'dlss_fg_factor' {factor!r} outside 1..8"
            raise ConfigError(msg)
    for name in (
        "dlss_nr_intensity",
        "dlss_nr_colour",
        "dlss_nr_local_tone",
        "dlss_nr_skin_structure",
    ):
        value = extra.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            msg = f"{path}: '{name}' must be a number, got {value!r}"
            raise ConfigError(msg)
        if not 0.0 <= float(value) <= 2.0:
            msg = f"{path}: '{name}' {value!r} outside 0.0..2.0"
            raise ConfigError(msg)
        extra[name] = float(value)
    enabled = extra.get("watermark_enabled")
    if enabled is not None:
        if isinstance(enabled, bool):
            pass
        elif not isinstance(enabled, int):
            msg = f"{path}: 'watermark_enabled' must be a bool, got {enabled!r}"
            raise ConfigError(msg)
        extra["watermark_enabled"] = bool(enabled)
    for name in ("watermark_image", "watermark_position"):
        value = extra.get(name)
        if value is not None and not isinstance(value, str):
            msg = f"{path}: '{name}' must be a string, got {type(value).__name__}"
            raise ConfigError(msg)
    position = extra.get("watermark_position")
    if isinstance(position, str) and position and position not in WATERMARK_POSITIONS:
        msg = f"{path}: 'watermark_position' {position!r}: expected one of {WATERMARK_POSITIONS}"
        raise ConfigError(msg)
    for name, low, high in (
        ("watermark_scale", 0.02, 1.0),
        ("watermark_opacity", 0.0, 1.0),
        ("watermark_padding", 0.0, 0.2),
    ):
        value = extra.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            msg = f"{path}: '{name}' must be a number, got {value!r}"
            raise ConfigError(msg)
        if not low <= float(value) <= high:
            msg = f"{path}: '{name}' {value!r} outside {low}..{high}"
            raise ConfigError(msg)
        extra[name] = float(value)
    # video backend (docs/PLAN-10.md): backend membership + the tela knob
    # types, so a hand-edited config fails here instead of inside the render
    backend = extra.get("video_backend")
    if backend is not None and (not isinstance(backend, str) or backend not in VIDEO_BACKENDS):
        msg = f"{path}: 'video_backend' {backend!r}: expected one of {VIDEO_BACKENDS}"
        raise ConfigError(msg)
    tela_mode = extra.get("tela_mode")
    if tela_mode is not None and (not isinstance(tela_mode, str) or tela_mode not in TELA_MODES):
        msg = f"{path}: 'tela_mode' {tela_mode!r}: expected one of {TELA_MODES}"
        raise ConfigError(msg)
    for name in ("tela_models_dir", "tela_checkpoint", "tela_lora", "tela_extra_args"):
        value = extra.get(name)
        if value is not None and not isinstance(value, str):
            msg = f"{path}: '{name}' must be a string, got {type(value).__name__}"
            raise ConfigError(msg)
    for name, lo, hi in (("tela_width", 64, 8192), ("tela_height", 64, 8192), ("tela_steps", 1, 64)):
        value = extra.get(name)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            msg = f"{path}: '{name}' must be a whole number, got {value!r}"
            raise ConfigError(msg)
        if not lo <= value <= hi:
            msg = f"{path}: '{name}' {value!r} outside {lo}..{hi}"
            raise ConfigError(msg)
    for name in ("tela_spark", "tela_upscaler"):
        value = extra.get(name)
        if value is not None and not isinstance(value, bool):
            msg = f"{path}: '{name}' must be a bool, got {value!r}"
            raise ConfigError(msg)
    # (the dlss encoder + rate come from the project codecs settings, not
    # from the season config; a stored dlss_crf is an unknown field now and
    # simply drops out of the loaded config)


def save_config(path: Path, data: dict[str, Any]) -> None:
    save_json(path, data)


def season_dirs(root: Path, account: str, season: str) -> dict[str, Path]:
    """Standard folder layout for a season (docs/TASK.md project layout)."""
    base = root / account / season
    return {
        "base": base,
        "audio": base / "audio",
        "analysis": base / "audio" / "analysis",
        "asr": base / "audio" / "asr",
        "prompt": base / "prompt",
        "image": base / "image",
        "image_analysis": base / "image" / "analysis",
        "video": base / "video",
        "raw": base / "video" / "raw",
    }


def new_episode_file(dir_: Path, episode: str, start: float, end: float) -> tuple[Path, str]:
    """Episode output path + timecode string: e01-000123.45-000145.50.mp3.

    Sub-second precision keeps the LLM's exact picks; the file stem stays
    lexicographically sortable because all components are fixed-width with a
    literal decimal point (sorts before the point's neighbors in ASCII order
    only across equal HHMMSS, which is still the correct ordering).
    """
    tc = f"{timecode(start)}-{timecode(end)}"
    return dir_ / f"{episode}-{tc}.mp3", tc


def timecode(seconds: float) -> str:
    """Zero-padded HHMMSS.cc timecode string (centiseconds).

    Fixed-width components keep lexicographic ordering equal to numeric; the
    '.' separator sorts fine (any digit < '.' < any digit is false, but all
    timecodes share the same shape so comparison stays well-defined).
    """
    total = max(0.0, float(seconds))
    # round to whole centiseconds first so 59.9997 -> 60.000 rolls seconds
    centis_total = round(total * 100)
    hours, rem = divmod(centis_total, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, centis = divmod(rem, 100)
    return f"{hours:02d}{minutes:02d}{secs:02d}.{centis:02d}"
