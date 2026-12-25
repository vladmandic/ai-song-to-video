"""Config model for project, account, and season levels (docs/PLAN-1.md phase B).

Three config.json files are managed here:

- `project/config.json` - main config (llm endpoint, model, api key, asr
  device, ffmpeg path, 7c codec settings; also a stored llm api-key fallback)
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

CONFIG_VERSION = 1
DEFAULT_PROJECT_ROOT = "project"
DEFAULT_LLM_BASE_URL = "http://localhost:8080"
# secret VALUE fallback; the env var NAME default lives in DEFAULT_LLM_API_KEY_ENV
DEFAULT_LLM_API_KEY = "test"
DEFAULT_LLM_API_KEY_ENV = "SOCIALS_LLM_API_KEY"
DEFAULT_LLM_MODEL = "local-model"
DEFAULT_ASR_DEVICE = ""  # empty = auto-detect (cuda when available, else cpu)
DEFAULT_FFMPEG_PATH = ""  # empty = resolve ffmpeg/ffprobe from PATH
# 7c compression: codec family, hardware preference, and one quality slider the
# ffmpeg layer maps onto encoder-specific rates
DEFAULT_CODEC_NAME = "av1"  # av1 | x265 | x264
DEFAULT_CODEC_HW = True  # hardware encoder first, software as fallback
DEFAULT_CODEC_QUALITY = 5  # 0-10; 5 keeps the pre-slider AV1 default

DEFAULT_PROVIDER = "pixverse"
DEFAULT_PROVIDER_MODEL = "v7"
DEFAULT_RESOLUTION = "1080p"
DEFAULT_ASPECT_RATIO = "9:16"
# prompts-workflow tweaks: per-episode ranges the prompts workflow samples one
# random value from for every episode (min <= max; both ends inclusive)
DEFAULT_TEXT_SHARE_RANGE = (40, 80)  # percent of lyric cues -> on-screen text
DEFAULT_CUTS_RANGE = (2, 6)  # camera cuts (seams) per episode
DEFAULT_CHARACTER_RANGE = (50, 80)  # percent of sequences featuring @character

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
    def from_dict(data: dict[str, Any]) -> LlmConfig:
        known = {f.name for f in fields(LlmConfig)}
        return LlmConfig(**{k: v for k, v in data.items() if k in known})


@dataclass
class ProjectConfig:
    """project/config.json."""

    version: int = CONFIG_VERSION
    llm: LlmConfig = field(default_factory=LlmConfig)
    asr_device: str = DEFAULT_ASR_DEVICE  # torch device for the asr workflow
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
            "asr_device": self.asr_device,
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
    episode_count: int = 8
    episode_duration: float = 15.0
    auto_episodes: bool = False  # init --episodes auto: tile the whole track start to end
    ref_audio: bool = False  # legacy: run options decide now; kept for old config.json files
    prompt_hints: str = ""  # season/story hints for the prompts and captions workflows
    character_name: str = ""  # manual character name; empty = LLM invents one
    system_instructions: str = ""  # prompts workflow: appended to every system prompt
    prompt_instructions: str = ""  # prompts workflow: appended to every user prompt
    # prompts-workflow tweaks: one random value per range is sampled for each
    # episode at run time (0-100 percent of cues; 0-10 camera cuts/seams)
    text_share_min: int = DEFAULT_TEXT_SHARE_RANGE[0]
    text_share_max: int = DEFAULT_TEXT_SHARE_RANGE[1]
    cuts_min: int = DEFAULT_CUTS_RANGE[0]
    cuts_max: int = DEFAULT_CUTS_RANGE[1]
    character_min: int = DEFAULT_CHARACTER_RANGE[0]
    character_max: int = DEFAULT_CHARACTER_RANGE[1]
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
    asr_device = os.environ.get("SOCIALS_ASR_DEVICE") or str(data.get("asr_device", ""))
    ffmpeg_path = os.environ.get("SOCIALS_FFMPEG_PATH") or str(data.get("ffmpeg_path", ""))
    codecs = CodecConfig.from_dict(data.get("codecs", {}), path)
    return ProjectConfig(
        version=CONFIG_VERSION,
        llm=llm,
        asr_device=asr_device,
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
    path = root / account / season / "config.json"
    data = load_json(path)
    _check_version(data, path)
    reserved = {"account", "season", "version", "path"}
    known = {f.name for f in fields(SeasonConfig)}
    extra = {k: v for k, v in data.items() if k in known and k not in reserved}
    if "prompt_hints" not in extra and isinstance(data.get("theme"), str):
        extra["prompt_hints"] = data["theme"]  # pre-rename config.json compat
    _validate_season_fields(path, extra)
    return SeasonConfig(
        account=account,
        season=season,
        version=CONFIG_VERSION,
        path=path,
        **extra,
    )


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
        "theme",
        "prompt_hints",
        "character_name",
        "system_instructions",
        "prompt_instructions",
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
    # tweak ranges: whole numbers, inside their bounds, min <= max
    ranges = (
        ("text_share_min", 100),
        ("text_share_max", 100),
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
