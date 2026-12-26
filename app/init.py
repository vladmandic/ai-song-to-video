"""Workflow 1 - initialize a project (docs/PLAN-1.md phase C).

Creates project/config.json, account config, season config and the folder tree,
copies song + character images in, and pings the LLM endpoint (non-fatal).
Run standalone: `python -m app.init` or via `socials init`.
"""

from __future__ import annotations

import argparse
import shutil
from collections.abc import Callable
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
    parser.add_argument("--audio", default="", help="source song audio file")
    parser.add_argument("--video", default="", help="source video file; its audio track is extracted to mp3")
    parser.add_argument("--image", required=True, help="character image file")
    parser.add_argument("--style-image", default="", help="optional style image file")
    parser.add_argument(
        "--episodes",
        default="8",
        help="episode count (1-99) or 'auto' (song length / episode duration)",
    )
    parser.add_argument("--episode-duration", type=float, default=15.0)
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--provider-model", default=DEFAULT_PROVIDER_MODEL)
    parser.add_argument("--resolution", default=DEFAULT_RESOLUTION)
    parser.add_argument("--aspect-ratio", default=DEFAULT_ASPECT_RATIO)
    parser.add_argument("--prompt-hints", default="", help="optional season plot/theme hints for prompts")
    parser.add_argument(
        "--system-instructions",
        default="",
        help="prompts workflow: appended to every system prompt",
    )
    parser.add_argument(
        "--prompt-instructions",
        default="",
        help="prompts workflow: appended to every user prompt",
    )
    parser.add_argument(
        "--character-name",
        default="",
        help="manual character name; when empty an LLM invents one from the image",
    )
    parser.add_argument(
        "--text-share-min",
        type=int,
        default=config.DEFAULT_TEXT_SHARE_RANGE[0],
        help="tweak: lower bound (0-100) of the per-episode on-screen-text share range",
    )
    parser.add_argument(
        "--text-share-max",
        type=int,
        default=config.DEFAULT_TEXT_SHARE_RANGE[1],
        help="tweak: upper bound (0-100) of the per-episode on-screen-text share range",
    )
    parser.add_argument(
        "--cuts-min",
        type=int,
        default=config.DEFAULT_CUTS_RANGE[0],
        help="tweak: lower bound (0-10) of the per-episode camera-cuts range",
    )
    parser.add_argument(
        "--cuts-max",
        type=int,
        default=config.DEFAULT_CUTS_RANGE[1],
        help="tweak: upper bound (0-10) of the per-episode camera-cuts range",
    )
    parser.add_argument(
        "--character-min",
        type=int,
        default=config.DEFAULT_CHARACTER_RANGE[0],
        help="tweak: lower bound (0-100) of the per-episode character-presence range",
    )
    parser.add_argument(
        "--character-max",
        type=int,
        default=config.DEFAULT_CHARACTER_RANGE[1],
        help="tweak: upper bound (0-100) of the per-episode character-presence range",
    )
    parser.add_argument("--llm-base-url", default=DEFAULT_LLM_BASE_URL)
    parser.add_argument("--llm-model", default=DEFAULT_LLM_MODEL)
    parser.add_argument("--force", action="store_true", help="re-initialize even if season exists")
    return parser


def _place_media(src: Path, dst: Path, convert: Callable[[Path, Path], Path]) -> Path:
    if not src.is_file():
        msg = f"input file not found: {src}"
        raise ConfigError(msg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if _same_file(src, dst):
        # e.g. a file uploaded straight into its final season location
        log.info('file="%s" already in place; skipping', dst)
        return dst
    log.info('converting file="%s" -> file="%s"', src, dst)
    convert(src, dst)
    return dst


def _normalized_media_name(src: Path, prefix: str, keep_png: bool = False) -> str:
    """Canonical media name `<prefix>-<stem><ext>`.

    Idempotent when the source already carries the prefix: web uploads are
    stored as `char-<stem>.*` and init receives that path back, so blindly
    re-prefixing would produce `char-char-<stem>.*` duplicates.
    keep_png forces png: jpeg has no alpha channel, so the watermark (or any
    transparent mark) must not be flattened into an opaque jpeg.
    Non-png sources with no alpha are normalized to jpeg either way.
    """
    stem = src.stem
    base = stem[len(prefix) + 1 :] if prefix and stem.startswith(f"{prefix}-") else stem
    suffix = src.suffix.lower()
    ext = suffix if keep_png and suffix == ".png" else ".jpg"
    return f"{prefix}-{base}{ext}"


def _place_and_clean(
    src: Path, image_dir: Path, prefix: str, convert: Callable[[Path, Path], Path], keep_png: bool = False
) -> Path:
    """Place src into image_dir under its canonical name, then drop a left-behind
    duplicate of the SAME artwork under the old extension convention (e.g. a
    `char-x.jpg` superseded by `char-x.png`) so one artwork never lingers as two
    images. Sources from elsewhere are left untouched."""
    dst = image_dir / _normalized_media_name(src, prefix, keep_png)
    placed = _place_media(src, dst, convert)
    if src.parent.resolve() != image_dir.resolve():
        return placed
    # stale duplicate of the placed artwork under another extension (e.g. a
    # left-behind watermark.jpg when the watermark is a watermark.png): same
    # stem, different extension. Files with other stems (char-old.jpg vs
    # char-new.png) are different artworks and stay.
    keep = {src.resolve(), placed.resolve()}
    for stale in image_dir.iterdir():
        if stale.stem != placed.stem or stale.suffix.lower() == placed.suffix.lower():
            continue
        if stale.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            continue
        if stale.resolve() in keep:
            continue
        log.info('removing superseded upload file="%s"', stale)
        stale.unlink()
    return placed


def _parse_episodes(raw: str) -> int | None:
    """Episode count: an int, or None for the 'auto' sentinel."""
    if raw.strip().lower() == "auto":
        return None
    try:
        value = int(raw)
    except ValueError:
        msg = f"--episodes must be an integer or 'auto', got: {raw!r}"
        raise ConfigError(msg) from None
    if not 1 <= value <= 99:
        msg = f"--episodes out of range (1-99): {value}"
        raise ConfigError(msg)
    return value


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return False


def initialize(args: argparse.Namespace) -> Path:
    root = Path(args.project_root)
    account = config.validate_name(args.account, "account")
    season = config.validate_season(args.season)
    if bool(args.audio) == bool(args.video):
        msg = "init needs exactly one of --audio or --video"
        raise ConfigError(msg)
    episode_spec = _parse_episodes(str(args.episodes))
    # fail before any media is placed: a 0/negative duration divided by the
    # song length below would otherwise traceback after the copy work. The
    # range matches config._validate_season_fields / the API models (0, 600]
    if not 0 < args.episode_duration <= 600:
        msg = f"--episode-duration must be in (0, 600], got {args.episode_duration}"
        raise ConfigError(msg)
    ffmpeg_tools.ensure_available()

    dirs = season_dirs(root, account, season)
    season_config_path = dirs["base"] / "config.json"
    if season_config_path.exists():
        if not args.force:
            msg = f"season already exists: {season_config_path} (use --force to re-init)"
            raise ConfigError(msg)
        # re-init with a new song: drop stale segments so they cannot mix with
        # the new analysis (config is rewritten below; prompts/captions/manifests
        # reference the old song by sha and are stale by design). The glob is
        # prefix-based on purpose: fixed-width timecode patterns silently stop
        # matching when the timecode format changes.
        removed = 0
        for pattern in ("e[0-9][0-9]-*.mp3", "e[0-9][0-9]-*.mp4"):
            for stale in sorted(dirs["audio"].glob(pattern)):
                stale.unlink()
                removed += 1
        log.info(
            "re-initializing %s/%s; removed %d stale episode segment(s)",
            account,
            season,
            removed,
        )
    else:
        dirs["base"].mkdir(parents=True, exist_ok=True)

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
        project = ProjectConfig(llm=config.LlmConfig(model=args.llm_model, base_url=args.llm_base_url))
        config.save_config(project_config_path, project.to_dict())
    project = config.load_project_config(root)
    log.info('project config: config="%s"', project_config_path)

    # account config
    account_dir = root / account
    account_dir.mkdir(parents=True, exist_ok=True)
    config.save_config(account_dir / "config.json", {"version": config.CONFIG_VERSION, "account": account})

    # season folder tree
    for key in ("audio", "analysis", "asr", "prompt", "image", "image_analysis", "video"):
        dirs[key].mkdir(parents=True, exist_ok=True)

    # media: normalized on copy - song -> 44.1 kHz mp3, images -> RGB jpeg.
    # --video: keep the source video in audio/ (episode video segments are cut
    # from it) and extract its audio track as the song.
    song_stem = f"{account}-{season}-song"
    video_file = ""
    if args.video:
        video_src = Path(args.video)
        if not video_src.is_file():
            msg = f"input file not found: {video_src}"
            raise ConfigError(msg)
        video_dst = dirs["audio"] / f"{song_stem}{video_src.suffix.lower()}"
        if not _same_file(video_src, video_dst):
            log.info('copying video file="%s" -> file="%s"', video_src, video_dst)
            shutil.copy2(video_src, video_dst)
        ffmpeg_tools.normalize_song(video_dst, dirs["audio"] / f"{song_stem}.mp3")
        audio_src = video_dst
        video_file = video_dst.name
    else:
        audio_src = Path(args.audio)
        _place_media(audio_src, dirs["audio"] / f"{song_stem}.mp3", ffmpeg_tools.normalize_song)
    char_src = Path(args.image)
    _place_and_clean(char_src, dirs["image"], "char", ffmpeg_tools.normalize_image)
    if args.style_image:
        style_src = Path(args.style_image)
        _place_and_clean(style_src, dirs["image"], "style", ffmpeg_tools.normalize_image)

    episodes = episode_spec
    if episodes is None:
        song_path = dirs["audio"] / f"{song_stem}.mp3"
        song_duration = ffmpeg_tools.probe_duration(song_path)
        episodes = max(1, round(song_duration / args.episode_duration))
        if episodes > 99:
            # episode_id caps at e99; saving 180 here would crash analyze later
            log.warning("auto episodes %d exceeds the 99 limit; capping to 99", episodes)
            episodes = 99
        log.info(
            "episodes=auto -> %d (song duration=%.1fs target=%.1fs)",
            episodes,
            song_duration,
            args.episode_duration,
        )
        if song_duration < 0.5 * args.episode_duration:
            log.warning(
                "song much shorter than the episode target: duration=%.1fs target=%.1fs;"
                " tiling will produce short segments",
                song_duration,
                args.episode_duration,
            )

    season_cfg = SeasonConfig(
        account=account,
        season=season,
        provider=args.provider,
        provider_model=args.provider_model,
        resolution=args.resolution,
        aspect_ratio=args.aspect_ratio,
        episode_count=episodes,
        episode_duration=args.episode_duration,
        auto_episodes=episode_spec is None,
        prompt_hints=args.prompt_hints,
        system_instructions=args.system_instructions,
        prompt_instructions=args.prompt_instructions,
        character_name=args.character_name,
        text_share_min=args.text_share_min,
        text_share_max=args.text_share_max,
        cuts_min=args.cuts_min,
        cuts_max=args.cuts_max,
        character_min=args.character_min,
        character_max=args.character_max,
        song=audio_src.stem,
        song_file=f"{song_stem}.mp3",
        video_file=video_file,
    )
    config.save_config(season_config_path, season_cfg.to_dict())
    log.info('season config: config="%s"', season_config_path)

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
