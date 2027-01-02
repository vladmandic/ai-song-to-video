"""Finalize workflow - local post-processing of the renders (7b/7c/7d).

The video workflow (app/video.py) spends credits on the provider renders;
this workflow does all of the local finishing: 7b reattach the original song
segment audio onto each episode, 7c compress with the configured codec, 7d
concatenate the season into <season>-full.mp4 and overlay the original song
track. Progress lives in video/manifest.json: episodes whose finished file
already carries the configured codec are skipped; --force redoes them, so a
mux/compress failure retries without re-spending provider credits. Run:
`python -m app.finalize` or `socials finalize`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app import config, progress
from app import ffmpeg as ffmpeg_tools
from app import video as video_tools
from app import watermark as watermark_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log


def needs_compress(entry: video_tools.EpisodeEntry) -> bool:
    return entry.compress in ("pending", "failed") and bool(entry.file)


def needs_finalize(entry: video_tools.EpisodeEntry, finished: Path, force: bool) -> bool:
    """True when the episode must be (re-)finalized (mux + compress)."""
    if entry.status != "completed" or not entry.file:
        return False
    if force:
        return True
    if needs_compress(entry):
        return True
    # a delivered file that lost its codec - or the whole artifact - starts over
    return not (finished.is_file() and video_tools.is_final(finished))


def finalize_episode(
    cfg: Any,
    dirs: dict[str, Path],
    entry: video_tools.EpisodeEntry,
    episode: str,
    episodes: list[dict[str, Any]],
    no_compress: bool,
) -> None:
    """7b mux the song segment, 7c compress; updates the manifest entry state.

    All failures are per-episode: the manifest is saved with compress="failed"
    so a later run retries the mux/compress instead of aborting the season.
    """
    name = video_tools.video_name(cfg, episode)
    raw = dirs[video_tools.RAW_DIR] / entry.file if entry.file else dirs[video_tools.RAW_DIR] / name
    if getattr(cfg, "mode", "audio") == "story":
        # story seasons keep the provider-generated audio: 7b has no song
        # segment to reattach, so the raw render is delivered as-is and only
        # compressed (7c). The audio track survives the compress unchanged.
        muxed = dirs["video"] / name
        if raw.is_file():
            raw.replace(muxed)
            entry.file = name
        elif not muxed.is_file():
            entry.compress = "failed"
            entry.compress_error = f"raw file missing for {episode}: {raw.name}"
            log.error("Finalize: episode='%s' raw='%s' missing", episode, raw.name)
            return
        if no_compress:
            entry.compress = "skipped"
            return
        if video_tools.is_final(muxed):
            entry.compress = "done"  # a compress already finished earlier
            entry.compress_error = ""
            return
        final_tmp = dirs[video_tools.RAW_DIR] / (name + ".compressed.mp4")
        try:
            ffmpeg_tools.compress(muxed, final_tmp)
            final_tmp.replace(muxed)
            entry.compress = "done"
            entry.compress_error = ""
        except ffmpeg_tools.FfmpegError as exc:
            entry.compress = "failed"
            entry.compress_error = str(exc)
            log.error("Finalize: episode='%s' compression failed error='%s'", episode, exc)
        return
    segment_audio = video_tools.find_segment(dirs["audio"], episode, episodes)
    if segment_audio is None:
        if raw.is_file():
            # deliver the raw file into video/ so the entry has an artifact
            raw.replace(dirs["video"] / name)
            entry.file = name
            entry.compress = "pending"  # retry when the segment appears later
            entry.compress_error = f"no audio segment for {episode}"
            log.warning("Finalize: episode='%s' error='%s' (retry once the segment exists)", episode, entry.compress_error)
        else:
            entry.compress = "failed"
            entry.compress_error = f"no audio segment and no raw file for {episode}"
            log.error("Finalize: episode='%s' error='%s'", episode, entry.compress_error)
        return
    muxed = dirs["video"] / name
    if not raw.is_file():
        # the raw file may already have been delivered into video/ (the
        # segment-missing branch moves it there) or pruned by a disk cleanup:
        # the video/ artifact is the compress source now, so a pending/failed
        # compress completes instead of sticking forever on "raw missing"
        if not muxed.is_file():
            entry.compress = "failed"
            entry.compress_error = f"raw file missing for {episode}: {raw.name}"
            log.error("Finalize: episode='%s' raw='%s' missing error='%s'", episode, raw.name, entry.compress_error)
            return
        entry.file = name
        if no_compress:
            entry.compress = "skipped"
            return
        if video_tools.is_final(muxed):
            entry.compress = "done"  # a compress already finished earlier
            entry.compress_error = ""
            return
        log.info(
            "Finalize: episode='%s' raw='%s' pruned; continuing from the delivered file",
            episode,
            raw.name,
        )
        # re-mux is idempotent: the same song segment replaces the audio track
        try:
            remux_tmp = dirs[video_tools.RAW_DIR] / (name + ".remux.mp4")
            ffmpeg_tools.mux_audio(muxed, segment_audio, remux_tmp)
            remux_tmp.replace(muxed)
        except ffmpeg_tools.FfmpegError as exc:
            entry.compress = "failed"
            entry.compress_error = str(exc)
            log.error("Finalize: episode='%s' audio re-mux failed error='%s'", episode, exc)
            return
    else:
        try:
            # through a temp file like every sibling path: a mux that dies
            # mid-write used to truncate the delivered artifact in place
            mux_tmp = dirs[video_tools.RAW_DIR] / (name + ".mux.mp4")
            ffmpeg_tools.mux_audio(raw, segment_audio, mux_tmp)
            mux_tmp.replace(muxed)
            entry.file = name
        except ffmpeg_tools.FfmpegError as exc:
            entry.compress = "failed"
            entry.compress_error = str(exc)
            log.error("Finalize: episode='%s' audio mux failed error='%s'", episode, exc)
            return
    if no_compress:
        entry.compress = "skipped"
        return
    final_tmp = dirs[video_tools.RAW_DIR] / (name + ".compressed.mp4")
    try:
        ffmpeg_tools.compress(muxed, final_tmp)
        final_tmp.replace(muxed)
        entry.compress = "done"
        entry.compress_error = ""
    except ffmpeg_tools.FfmpegError as exc:
        entry.compress = "failed"
        entry.compress_error = str(exc)
        log.error("Finalize: episode='%s' compression failed error='%s'", episode, exc)


def finalize(
    root: Path,
    account: str,
    season: str,
    force: bool,
    episodes_filter: str,
    no_compress: bool,
) -> int:
    """Mux/compress every generated episode, then concatenate the season (7d)."""
    cfg = load_season_config(root, account, config.validate_season(season))
    # project-level ffmpeg path + codec settings apply process-wide (7c)
    project_cfg = config.load_project_config(root)
    ffmpeg_tools.set_tool_path(project_cfg.ffmpeg_path)
    ffmpeg_tools.set_codecs(project_cfg.codecs)
    video_tools.set_codec(project_cfg.codecs.codec)
    dirs = season_dirs(root, account, cfg.season)
    episodes_path = dirs["analysis"] / "episodes.json"
    if not episodes_path.is_file():
        msg = f"{episodes_path}: not found (run analyze first)"
        raise ConfigError(msg)
    episodes = json.loads(episodes_path.read_text(encoding="utf-8"))["episodes"]

    selected = video_tools.parse_episodes_filter(episodes_filter) if episodes_filter else []
    ids = [str(entry.get("id")) for entry in episodes]
    targets = selected or ids
    unknown = [ep for ep in targets if ep not in ids]
    if unknown:
        msg = f"episodes {', '.join(unknown)} not in episodes.json"
        raise ConfigError(msg)

    manifest = video_tools.load_manifest(dirs)
    did_work = False  # any burn/mux/concat generated; an all-reused pass exits EXIT_REUSED
    # 7a watermark pass: burns the configured watermark into every raw render
    # BEFORE the mux/compress plan, so a re-burn re-runs finalize and a
    # disabled watermark leaves untouched raws alone
    if cfg.watermark_enabled:
        wm_options = watermark_tools.watermark_options(cfg)
        for episode, entry in manifest.entries.items():
            if episode not in targets or entry.status != "completed" or not entry.file:
                continue
            try:
                raw_path = dirs[video_tools.RAW_DIR] / entry.file
                if not raw_path.is_file():
                    continue
                # the sidecar check BEFORE the pass separates "the raw carries
                # this watermark already" from "the pass just burned it": only
                # an actual change under a delivered entry re-arms compress,
                # so unchanged runs never rewrite every final video
                was_watermarked = watermark_tools.episode_watermarked(dirs, wm_options, entry.file)
                burned = watermark_tools.watermark_episode(cfg, dirs, episode, force)
                if burned:
                    did_work = True
                # re-arm ANY non-manual entry, not only fully-compressed ones:
                # a --no-compress ("skipped") or retry-pending entry also
                # carries a delivered video the re-burn must replace (is_final
                # would otherwise skip it forever); only user-placed ("manual")
                # artifacts are left alone
                if burned and entry.compress != "manual" and not was_watermarked and not force:
                    entry.compress = "pending"
                    entry.compress_error = ""
            # one bad episode must not abort the season here either: the
            # entry keeps its current state and the finalize plan below
            # decides what (if anything) to redo
            except OSError as exc:
                log.error("Finalize: episode='%s' watermark step failed error='%s'", episode, exc)
    todo: list[tuple[str, video_tools.EpisodeEntry]] = []
    for episode in targets:
        entry = manifest.entries.get(episode)
        if entry is None or entry.status != "completed":
            log.warning("Finalize: episode='%s' not generated yet (run video first); skipping", episode)
            continue
        finished = dirs["video"] / entry.file if entry.file else dirs["video"] / video_tools.video_name(cfg, episode)
        if not needs_finalize(entry, finished, force):
            log.info("Finalize: episode='%s' already finalized (skip)", episode)
            continue
        todo.append((episode, entry))

    # one step per episode plus the full-video concat; up-to-date entries and
    # failures advance the bar too, so the run always reaches its total
    steps = len(todo) + 1
    progress.begin(steps, "finalize")
    run_id = progress.current()
    failures = 0
    for done, (episode, entry) in enumerate(todo, start=1):
        if run_id is not None and progress.cancelled(run_id):
            log.info("Finalize: run cancelled; stopping before the full-video step")
            return 0
        try:
            finalize_episode(cfg, dirs, entry, episode, episodes, no_compress)
        # one bad episode must not abort the season: an unexpected error
        # counts as a per-episode failure like the mux/compress error paths
        # pylint: disable-next=broad-exception-caught
        except Exception as exc:
            entry.compress = "failed"
            entry.compress_error = str(exc)
            log.error("Finalize: episode='%s' unexpected failure error='%s'", episode, exc, exc_info=True)
        video_tools.save_manifest(dirs, manifest)
        # only a recorded completion counts: needs_compress() ignores an entry
        # with no artifact at all, so a "failed" compress on a file-less entry
        # used to let the season exit 0 with a missing episode
        ok = entry.compress in ("done", "skipped")
        if not ok:
            failures += 1
        else:
            did_work = True
        progress.report(done, steps, f"{episode} {'done' if ok else 'failed'}")
    if failures:
        log.error(
            "Finalize: failed episodes=%d/%d; skipping the full-video step",
            failures,
            len(todo),
        )
        return 1
    concat_worked = video_tools.maybe_concat_full(cfg, dirs, manifest, episodes, preview=False, force=force)
    progress.report(steps, steps, "full video")
    return config.EXIT_REUSED if not (did_work or concat_worked) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="socials finalize",
        description="Re-mux, compress and concatenate the finished episode videos",
    )
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--episodes", default="", help="comma-separated episode filter (e01,e03)")
    parser.add_argument("--force", action="store_true", help="redo finalized entries")
    parser.add_argument("--no-compress", action="store_true", help="re-mux only; skip compression")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return finalize(
            Path(args.project_root),
            args.account,
            args.season,
            bool(args.force),
            str(args.episodes),
            bool(args.no_compress),
        )
    except (ConfigError, ffmpeg_tools.FfmpegError, ValueError) as exc:
        log.error("Finalize: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
