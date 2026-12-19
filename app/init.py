"""Workflow 1 - initialize a project (docs/PLAN-1.md phase C).

Creates project/config.json, account config, season config and the folder tree,
copies song + character images in, and pings the LLM endpoint (non-fatal).
Run standalone: `python -m app.init` or via `socials init`.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from app import config
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app.config import (
    DEFAULT_ASPECT_RATIO,
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    DEFAULT_PROVIDER,
    DEFAULT_PROVIDER_MODEL,
    DEFAULT_RESOLUTION,
    ConfigError,
    ProjectConfig,
    SeasonConfig,
    season_dirs,
)
from app.logger import log

DEFAULT_PROJECT_ROOT = config.DEFAULT_PROJECT_ROOT


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials init", description="Initialize a season project")
    parser.add_argument("--project-root", default=DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True, help="account name [a-z0-9_-]+")
    parser.add_argument("--season", required=True, help="season id, e.g. s01")
    parser.add_argument("--audio", required=True, help="source song audio file")
    parser.add_argument("--image", required=True, help="character image file")
    parser.add_argument("--style-image", default="", help="optional style image file")
    parser.add_argument("--episodes", type=int, default=8)
    parser.add_argument("--episode-duration", type=float, default=15.0)
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--provider-model", default=DEFAULT_PROVIDER_MODEL)
    parser.add_argument("--resolution", default=DEFAULT_RESOLUTION)
    parser.add_argument("--aspect-ratio", default=DEFAULT_ASPECT_RATIO)
    parser.add_argument("--theme", default="", help="optional season theme/plot hint")
    parser.add_argument("--llm-base-url", default=DEFAULT_LLM_BASE_URL)
    parser.add_argument("--llm-model", default=DEFAULT_LLM_MODEL)
    parser.add_argument("--force", action="store_true", help="re-initialize even if season exists")
    return parser


def _copy_media(src: Path, dst: Path) -> Path:
    if not src.is_file():
        msg = f"input file not found: {src}"
        raise ConfigError(msg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if _same_file(src, dst):
        # e.g. a file uploaded straight into its final season location
        log.info("%s already in place; skipping copy", dst)
        return dst
    shutil.copy2(src, dst)
    log.info("copied %s -> %s", src, dst)
    return dst


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return False


def initialize(args: argparse.Namespace) -> Path:
    root = Path(args.project_root)
    account = config.validate_name(args.account, "account")
    season = config.validate_season(args.season)
    ffmpeg_tools.ensure_available()

    dirs = season_dirs(root, account, season)
    season_config_path = dirs["base"] / "config.json"
    if season_config_path.exists() and not args.force:
        msg = f"season already exists: {season_config_path} (use --force to re-init)"
        raise ConfigError(msg)

    # main config (keep an existing one unless llm args are explicitly changed)
    project_config_path = root / "config.json"
    if project_config_path.exists():
        raw = config.load_json(project_config_path)
        if args.llm_base_url != DEFAULT_LLM_BASE_URL or args.llm_model != DEFAULT_LLM_MODEL:
            # merge into the raw dict: env overrides must not be frozen into the file
            llm_data = dict(raw.get("llm", {}))
            if args.llm_base_url != DEFAULT_LLM_BASE_URL:
                llm_data["base_url"] = args.llm_base_url
            if args.llm_model != DEFAULT_LLM_MODEL:
                llm_data["model"] = args.llm_model
            raw["llm"] = llm_data
            config.save_config(project_config_path, raw)
    else:
        project = ProjectConfig(
            llm=config.LlmConfig(model=args.llm_model, base_url=args.llm_base_url)
        )
        config.save_config(project_config_path, project.to_dict())
    project = config.load_project_config(root)
    log.info("project config: %s", project_config_path)

    # account config
    account_dir = root / account
    account_dir.mkdir(parents=True, exist_ok=True)
    config.save_config(
        account_dir / "config.json", {"version": config.CONFIG_VERSION, "account": account}
    )

    # season folder tree
    for key in ("audio", "analysis", "asr", "prompt", "image", "image_analysis", "video"):
        dirs[key].mkdir(parents=True, exist_ok=True)

    # media: audio renamed <account>-<season>-song.<ext>, original song name recorded
    audio_src = Path(args.audio)
    song_stem = f"{account}-{season}-song{audio_src.suffix.lower()}"
    _copy_media(audio_src, dirs["audio"] / song_stem)
    char_src = Path(args.image)
    _copy_media(char_src, dirs["image"] / f"char-{char_src.stem}{char_src.suffix.lower()}")
    if args.style_image:
        style_src = Path(args.style_image)
        _copy_media(style_src, dirs["image"] / f"style-{style_src.stem}{style_src.suffix.lower()}")

    season_cfg = SeasonConfig(
        account=account,
        season=season,
        provider=args.provider,
        provider_model=args.provider_model,
        resolution=args.resolution,
        aspect_ratio=args.aspect_ratio,
        episode_count=args.episodes,
        episode_duration=args.episode_duration,
        theme=args.theme,
        song=audio_src.stem,
        song_file=song_stem,
    )
    config.save_config(season_config_path, season_cfg.to_dict())
    log.info("season config: %s", season_config_path)

    # non-fatal endpoint ping
    if not llm_tools.ping(project.llm):
        log.warning("continuing despite unreachable LLM endpoint; analysis will skip llm steps")
    log.info("project initialized: %s/%s", account, season)
    return dirs["base"]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        initialize(args)
    except (ConfigError, ffmpeg_tools.FfmpegError) as exc:
        log.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
