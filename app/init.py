"""Workflow 1 - initialize a project (docs/PLAN-1.md phase C).

Creates project/config.json, account config, season config and the folder tree,
copies song + character images in, and pings the LLM endpoint (non-fatal).
Run standalone: `python -m app.init` or via `socials init`.
"""

from __future__ import annotations

import argparse
import json
import math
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
    # story mode (docs/PLAN-9.md): text-driven seasons without an input song;
    # the episode count is derived as ceil(--total-duration / --episode-duration)
    parser.add_argument("--mode", default="audio", choices=list(config.SEASON_MODES), help="season mode")
    parser.add_argument("--total-duration", type=float, default=0.0, help="story mode: total season length in seconds")
    parser.add_argument("--story-tone", default="", help="season story/genre tone (both modes)")
    parser.add_argument("--sound-direction", default="", help="story mode: desired provider-audio score/sfx direction")
    parser.add_argument(
        "--arc-style",
        default="episodic",
        choices=list(config.ARC_STYLES),
        help="story mode: beat scaffolding for the guides workflow",
    )
    parser.add_argument("--provider", default=DEFAULT_PROVIDER)
    parser.add_argument("--provider-model", default=DEFAULT_PROVIDER_MODEL)
    parser.add_argument("--resolution", default=DEFAULT_RESOLUTION)
    parser.add_argument("--aspect-ratio", default=DEFAULT_ASPECT_RATIO)
    # video render backend (docs/PLAN-10.md) + tela local-render knobs
    parser.add_argument("--video-backend", default=config.DEFAULT_VIDEO_BACKEND, choices=list(config.VIDEO_BACKENDS))
    parser.add_argument(
        "--tela-mode",
        default=config.DEFAULT_TELA_MODE,
        choices=list(config.TELA_MODES),
        help="local backend sub-mode: tela serve daemon or per-episode tela render",
    )
    parser.add_argument("--tela-models-dir", default=config.DEFAULT_TELA_MODELS_DIR)
    parser.add_argument("--tela-checkpoint", default=config.DEFAULT_TELA_CHECKPOINT)
    parser.add_argument("--tela-lora", default=config.DEFAULT_TELA_LORA)
    parser.add_argument("--tela-width", type=int, default=config.DEFAULT_TELA_WIDTH)
    parser.add_argument("--tela-height", type=int, default=config.DEFAULT_TELA_HEIGHT)
    parser.add_argument("--tela-steps", type=int, default=config.DEFAULT_TELA_STEPS)
    parser.add_argument(
        "--tela-spark",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="tela local backend: --spark flag (default: on)",
    )
    parser.add_argument(
        "--tela-upscaler",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="tela local backend: relayvsr upscaler (default: off)",
    )
    parser.add_argument("--tela-extra-args", default="", help="tela local backend: extra render flags")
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
        help="tweak: upper bound (0-100) of the per-episode lyrics on-screen-text share range",
    )
    parser.add_argument(
        "--narrative-share-min",
        type=int,
        default=config.DEFAULT_NARRATIVE_SHARE_RANGE[0],
        help="tweak: lower bound (0-100) of the per-episode narrative-caption share range",
    )
    parser.add_argument(
        "--narrative-share-max",
        type=int,
        default=config.DEFAULT_NARRATIVE_SHARE_RANGE[1],
        help="tweak: upper bound (0-100) of the per-episode narrative-caption share range",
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


def _write_json_if_changed(path: Path, data: dict) -> bool:
    """Write path with data when its content would differ; True when written.

    init re-runs rewrite the same configs and episode plans every time;
    comparing first keeps a no-op re-init observable as EXIT_REUSED
    (nothing generated, per the workflow exit-code convention).
    """
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    config.save_json(path, data)
    return True


def _place_media(src: Path, dst: Path, convert: Callable[[Path, Path], Path]) -> tuple[Path, bool]:
    """Place src at dst (converting through convert); returns (dst, moved).

    moved=False means the file was already in place - no work was done."""
    if not src.is_file():
        msg = f"input file not found: {src}"
        raise ConfigError(msg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if _same_file(src, dst):
        # e.g. a file uploaded straight into its final season location
        log.info("Init: file='%s' in place; skipping", dst)
        return dst, False
    log.info("Init: converting src='%s' dst='%s'", src, dst)
    convert(src, dst)
    return dst, True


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


def _place_and_clean(src: Path, image_dir: Path, prefix: str, convert: Callable[[Path, Path], Path], keep_png: bool = False) -> tuple[Path, bool]:
    """Place src into image_dir under its canonical name, then drop a left-behind
    duplicate of the SAME artwork under the old extension convention (e.g. a
    `char-x.jpg` superseded by `char-x.png`) so one artwork never lingers as two
    images. The dedupe runs for sources from anywhere: a previously uploaded
    duplicate living in image/ is just as stale as a left-behind one.

    Returns (placed, moved): moved=False when nothing changed on disk."""
    dst = image_dir / _normalized_media_name(src, prefix, keep_png)
    placed, moved = _place_media(src, dst, convert)
    # stale duplicate of the placed artwork under another extension (e.g. a
    # left-behind watermark.jpg when the watermark is a watermark.png): same
    # stem, different extension. Files with other stems (char-old.jpg vs
    # char-new.png) are different artworks and stay.
    keep = {src.resolve(), placed.resolve()}
    removed_stale = 0
    for stale in image_dir.iterdir():
        if stale.stem != placed.stem or stale.suffix.lower() == placed.suffix.lower():
            continue
        if stale.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            continue
        if stale.resolve() in keep:
            continue
        log.info("Init: removing superseded upload='%s'", stale)
        stale.unlink()
        removed_stale += 1
    return placed, moved or removed_stale > 0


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


def initialize(args: argparse.Namespace) -> int:
    """Create/re-create the season. Returns the workflow exit code: 0 when
    something changed on disk, `config.EXIT_REUSED` when a re-init left every
    file byte-identical (nothing generated)."""
    root = Path(args.project_root)
    account = config.validate_name(args.account, "account")
    season = config.validate_season(args.season)
    mode = getattr(args, "mode", "audio")
    if mode == "story":
        # story seasons are text-driven: no input song, the episode plan comes
        # from the total duration instead
        if getattr(args, "audio", "") or getattr(args, "video", ""):
            msg = "story mode init takes no --audio/--video"
            raise ConfigError(msg)
        if not 0 < args.total_duration <= 99 * 600:
            msg = f"--total-duration must be in (0, {99 * 600}], got {args.total_duration}"
            raise ConfigError(msg)
    elif bool(args.audio) == bool(args.video):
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

    # fail before ANY media work: the re-init cleanup below unlinks the old
    # episode segments, so a missing input file would leave the season with
    # its old config and zero segments (and analyze then fails on find_segment)
    for candidate in (getattr(args, "audio", ""), getattr(args, "video", ""), args.image, args.style_image or ""):
        if candidate and not Path(candidate).is_file():
            msg = f"input file not found: {candidate}"
            raise ConfigError(msg)

    dirs = season_dirs(root, account, season)
    season_config_path = dirs["base"] / "config.json"
    did_work = False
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
        did_work = removed > 0
        log.info(
            "Init: reinitialized account='%s' season='%s' removed stale segments=%d",
            account,
            season,
            removed,
        )
    else:
        # a brand-new season always generates something (the config + tree)
        did_work = True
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
            did_work = True
    else:
        project = ProjectConfig(llm=config.LlmConfig(model=args.llm_model, base_url=args.llm_base_url))
        config.save_config(project_config_path, project.to_dict())
        did_work = True
    project = config.load_project_config(root)
    log.info("Init: project config='%s'", project_config_path)

    # account config
    account_dir = root / account
    account_dir.mkdir(parents=True, exist_ok=True)
    # NB: the helper must be called unconditionally - `did_work or helper(...)`
    # would short-circuit the write away once did_work is already True
    changed = _write_json_if_changed(account_dir / "config.json", {"version": config.CONFIG_VERSION, "account": account})
    did_work = did_work or changed

    # season folder tree
    for key in ("audio", "analysis", "asr", "prompt", "image", "image_analysis", "video"):
        dirs[key].mkdir(parents=True, exist_ok=True)

    # media: normalized on copy - song -> 44.1 kHz mp3, images -> RGB jpeg.
    # --video: keep the source video in audio/ (episode video segments are cut
    # from it) and extract its audio track as the song. Story seasons copy no
    # song at all: the narrative is text-driven.
    song_stem = f"{account}-{season}-song"
    video_file = ""
    song, song_file = "", ""
    if mode == "story":
        pass  # no input song; episodes.json is tiled from the durations below
    elif args.video:
        video_src = Path(args.video)
        if not video_src.is_file():
            msg = f"input file not found: {video_src}"
            raise ConfigError(msg)
        video_dst = dirs["audio"] / f"{song_stem}{video_src.suffix.lower()}"
        if not _same_file(video_src, video_dst):
            log.info("Init: copying video src='%s' dst='%s'", video_src, video_dst)
            shutil.copy2(video_src, video_dst)
        # the song normalize always re-encodes: a video-sourced season counts
        # as work on every init run
        did_work = True
        ffmpeg_tools.normalize_song(video_dst, dirs["audio"] / f"{song_stem}.mp3")
        song, song_file = video_dst.stem, f"{song_stem}.mp3"
        # analyze() cuts the episode video segments from this file and measures
        # coverage on it; without the name recorded here the whole video path
        # in analyze stays dead
        video_file = video_dst.name
    else:
        audio_src = Path(args.audio)
        _, moved = _place_media(audio_src, dirs["audio"] / f"{song_stem}.mp3", ffmpeg_tools.normalize_song)
        did_work = did_work or moved
        song, song_file = audio_src.stem, f"{song_stem}.mp3"
    char_src = Path(args.image)
    _, moved = _place_and_clean(char_src, dirs["image"], "char", ffmpeg_tools.normalize_image)
    did_work = did_work or moved
    if args.style_image:
        style_src = Path(args.style_image)
        _, moved = _place_and_clean(style_src, dirs["image"], "style", ffmpeg_tools.normalize_image)
        did_work = did_work or moved

    episodes = episode_spec
    if mode == "story":
        # deterministic episode plan: ceil so the season covers the declared
        # total; the 99 cap matches episode_id's hard limit
        episodes = math.ceil(args.total_duration / args.episode_duration)
        if episodes > 99:
            msg = f"story total duration {args.total_duration}s / episode duration {args.episode_duration}s derives {episodes} episodes (> 99)"
            raise ConfigError(msg)
        log.info(
            "Init: story mode episodes=%d total=%.1fs target=%.1fs",
            episodes,
            args.total_duration,
            args.episode_duration,
        )
    elif episodes is None:
        song_path = dirs["audio"] / f"{song_stem}.mp3"
        song_duration = ffmpeg_tools.probe_duration(song_path)
        episodes = max(1, round(song_duration / args.episode_duration))
        if episodes > 99:
            # episode_id caps at e99; saving 180 here would crash analyze later
            log.warning("Init: auto episodes=%d exceeds limit; capping to 99", episodes)
            episodes = 99
        log.info(
            "Init: episodes auto resolved=%d song duration=%.1fs target=%.1fs",
            episodes,
            song_duration,
            args.episode_duration,
        )
        if song_duration < 0.5 * args.episode_duration:
            log.warning(
                "Init: song shorter than episode target duration=%.1fs target=%.1fs; tiling will produce short segments",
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
        video_backend=args.video_backend,
        tela_mode=args.tela_mode,
        tela_models_dir=args.tela_models_dir,
        tela_checkpoint=args.tela_checkpoint,
        tela_lora=args.tela_lora,
        tela_width=args.tela_width,
        tela_height=args.tela_height,
        tela_steps=args.tela_steps,
        tela_spark=bool(args.tela_spark),
        tela_upscaler=bool(args.tela_upscaler),
        tela_extra_args=args.tela_extra_args,
        episode_count=episodes,
        episode_duration=args.episode_duration,
        # "tile the whole track" means nothing for a story season: its plan is
        # derived from the declared total, never from a song duration
        auto_episodes=episode_spec is None and mode != "story",
        mode=mode,
        story_total_duration=args.total_duration if mode == "story" else 0.0,
        story_tone=getattr(args, "story_tone", ""),
        sound_direction=getattr(args, "sound_direction", "") if mode == "story" else "",
        arc_style=getattr(args, "arc_style", "episodic") if mode == "story" else "episodic",
        prompt_hints=args.prompt_hints,
        system_instructions=args.system_instructions,
        prompt_instructions=args.prompt_instructions,
        character_name=args.character_name,
        text_share_min=args.text_share_min,
        text_share_max=args.text_share_max,
        narrative_share_min=args.narrative_share_min,
        narrative_share_max=args.narrative_share_max,
        cuts_min=args.cuts_min,
        cuts_max=args.cuts_max,
        character_min=args.character_min,
        character_max=args.character_max,
        song=song,
        song_file=song_file,
        video_file=video_file,
    )
    # validate the new config before it lands on disk: CLI arguments never go
    # through pydantic (only the API models do), so an out-of-range tela knob
    # or tweak value would otherwise brick EVERY later load of the season
    # pylint: disable-next=protected-access
    config._validate_season_fields(season_config_path, season_cfg.to_dict())
    changed = _write_json_if_changed(season_config_path, season_cfg.to_dict())
    did_work = did_work or changed
    log.info("Init: season config='%s'", season_config_path)

    if mode == "story":
        # deterministic episode plan: every episode is a fixed-duration window,
        # no audio segment files. Downstream readers (prompts/caption/dlss/
        # finalize/server status) only need id + numeric spans from this file.
        entries = [
            {
                "id": config.episode_id(i),
                "start": round((i - 1) * args.episode_duration, 3),
                "end": round(i * args.episode_duration, 3),
            }
            for i in range(1, episodes + 1)
        ]
        episodes_path = dirs["analysis"] / "episodes.json"
        changed = _write_json_if_changed(episodes_path, {"version": config.CONFIG_VERSION, "episodes": entries})
        did_work = did_work or changed
        log.info("Init: story episode plan file='%s' episodes=%d", episodes_path, episodes)

    # non-fatal endpoint ping
    if not llm_tools.ping(project.llm):
        log.warning("Init: llm endpoint unreachable; analysis will skip llm steps")
    log.info("Init: initialized account='%s' season='%s'", account, season)
    return 0 if did_work else config.EXIT_REUSED


IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")


def _first_of(prefix: str, image_dir: Path) -> str:
    """First placed image with the given name prefix ("" when none exist)."""
    candidates = sorted(p for p in image_dir.glob(f"{prefix}-*") if p.suffix.lower() in IMAGE_SUFFIXES)
    return str(candidates[0]) if candidates else ""


def re_init(root: Path, account: str, season: str, force: bool) -> int:
    """Re-run init from the stored season config (server `init` workflow).

    Story seasons re-tile episodes.json deterministically (force rewrites it);
    audio seasons re-place the existing song + character images. No LLM work.
    Returns the workflow exit code (0, or EXIT_REUSED when every file was
    already byte-identical).
    """
    cfg = config.load_season_config(root, account, season)
    dirs = season_dirs(root, account, season)
    char_image = _first_of("char", dirs["image"])
    if not char_image:
        msg = f"no character image on disk for {account}/{season}; upload one and re-init"
        raise ConfigError(msg)
    song_path = ""
    video_path = ""
    if cfg.mode != "story" and cfg.song_file and (dirs["audio"] / cfg.song_file).is_file():
        song_path = str(dirs["audio"] / cfg.song_file)
        # a video-sourced season stays video-sourced on re-init: the source
        # video (not the extracted mp3) is what analyze cuts episodes from
        video_src = dirs["audio"] / cfg.video_file if cfg.video_file else None
        if video_src is not None and video_src.is_file():
            video_path = str(video_src)
    elif cfg.mode != "story":
        # targeted error instead of "init needs exactly one of --audio or
        # --video", which is nonsense for a re-init that supplies nothing
        msg = f"song file missing for {account}/{season}; re-upload the media and re-init"
        raise ConfigError(msg)
    args = argparse.Namespace(
        project_root=str(root),
        account=account,
        season=season,
        mode=cfg.mode,
        audio="" if video_path else song_path,
        video=video_path,
        image=char_image,
        style_image=_first_of("style", dirs["image"]),
        # keep the auto-tiling semantics: passing the stored count would flip
        # auto_episodes to False and silently re-plan the season as manual
        episodes="auto" if cfg.auto_episodes else str(cfg.episode_count),
        total_duration=cfg.story_total_duration,
        episode_duration=cfg.episode_duration,
        story_tone=cfg.story_tone,
        sound_direction=cfg.sound_direction,
        arc_style=cfg.arc_style,
        provider=cfg.provider,
        provider_model=cfg.provider_model,
        resolution=cfg.resolution,
        aspect_ratio=cfg.aspect_ratio,
        video_backend=cfg.video_backend,
        tela_mode=cfg.tela_mode,
        tela_models_dir=cfg.tela_models_dir,
        tela_checkpoint=cfg.tela_checkpoint,
        tela_lora=cfg.tela_lora,
        tela_width=cfg.tela_width,
        tela_height=cfg.tela_height,
        tela_steps=cfg.tela_steps,
        tela_spark=cfg.tela_spark,
        tela_upscaler=cfg.tela_upscaler,
        tela_extra_args=cfg.tela_extra_args,
        prompt_hints=cfg.prompt_hints,
        system_instructions=cfg.system_instructions,
        prompt_instructions=cfg.prompt_instructions,
        character_name=cfg.character_name,
        text_share_min=cfg.text_share_min,
        text_share_max=cfg.text_share_max,
        narrative_share_min=cfg.narrative_share_min,
        narrative_share_max=cfg.narrative_share_max,
        cuts_min=cfg.cuts_min,
        cuts_max=cfg.cuts_max,
        character_min=cfg.character_min,
        character_max=cfg.character_max,
        llm_base_url=DEFAULT_LLM_BASE_URL,
        llm_model=DEFAULT_LLM_MODEL,
        # story re-tiles are deterministic and cheap: they never need --force
        # (the "season already exists" guard only protects song re-init work)
        force=force or cfg.mode == "story",
    )
    return initialize(args)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return initialize(args)
    except (ConfigError, ffmpeg_tools.FfmpegError) as exc:
        log.error("Init: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
