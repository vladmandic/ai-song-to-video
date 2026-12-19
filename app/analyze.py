"""Workflow 2 - analyze audio (docs/PLAN-1.md phase D).

Generates spectrogram + loudness telemetry, asks the LLM for insights and
per-episode timecodes, saves insights.json/episodes.json, and stream-copies
each episode segment. Idempotent: reuse artifacts newer than the source audio,
`--force` redoes everything. Run: `python -m app.analyze` or `socials audio`.
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
from pathlib import Path
from typing import Any

from app import config
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, new_episode_file, season_dirs
from app.logger import log

DURATION_TOLERANCE = 0.5  # episode duration is a target +/- 50%
DRIFT_WARN_SECONDS = 2.0

INSIGHTS_SYSTEM = (
    "You are a music analyst. Reply with strict JSON only, no prose."
    " Keys: genre (string), mood (string), tempo_bpm (number), key (string),"
    " energy (number 0-10), sections (array of {label, start, end} objects"
    " describing notable sections or transitions)."
)
EPISODES_SYSTEM = (
    "You are a music video editor choosing episode segments. Reply with strict JSON only."
)


def validate_insights(data: Any) -> dict[str, Any]:
    """Validate LLM insights JSON; raises ValueError with a clear reason."""
    if not isinstance(data, dict):
        msg = "insights must be a JSON object"
        raise ValueError(msg)
    for key in ("genre", "mood", "key"):
        if not isinstance(data.get(key), str) or not data.get(key):
            msg = f"insights missing string field '{key}'"
            raise ValueError(msg)
    if not isinstance(data.get("tempo_bpm"), (int, float)):
        msg = "insights missing numeric 'tempo_bpm'"
        raise ValueError(msg)
    if not isinstance(data.get("sections"), list) or not data["sections"]:
        msg = "insights missing non-empty 'sections' array"
        raise ValueError(msg)
    energy = data.get("energy")
    if not isinstance(energy, (int, float)) or not 0 <= energy <= 10:
        msg = "insights 'energy' must be a number between 0 and 10"
        raise ValueError(msg)
    return data


def validate_episodes(
    data: Any, duration: float, count: int, target: float
) -> list[tuple[float, float]]:
    """Validate LLM episode timecodes against track duration and episode targets."""
    if not isinstance(data, dict) or not isinstance(data.get("episodes"), list):
        msg = 'expected {"episodes": [...]} object'
        raise ValueError(msg)
    entries = data["episodes"]
    if len(entries) != count:
        msg = f"expected {count} episodes, got {len(entries)}"
        raise ValueError(msg)
    lo, hi = target * (1 - DURATION_TOLERANCE), target * (1 + DURATION_TOLERANCE)
    spans: list[tuple[float, float]] = []
    for entry in entries:
        start, end = entry.get("start"), entry.get("end")
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            msg = "episode entries need numeric start/end"
            raise ValueError(msg)
        if start < 0 or end > duration + 0.5 or end <= start:
            msg = f"episode span [{start}, {end}] outside track [0, {duration}]"
            raise ValueError(msg)
        if not lo <= end - start <= hi:
            msg = (
                f"episode span [{start}, {end}] not near target {target:.1f}s"
                f" (+/-{DURATION_TOLERANCE:.0%})"
            )
            raise ValueError(msg)
        spans.append((float(start), float(end)))
    if any(a[1] > b[0] + 0.001 for a, b in itertools.pairwise(spans)):
        msg = "episode spans overlap or are unordered"
        raise ValueError(msg)
    return spans


_M_LUFS_RE = re.compile(r"M:(-?\d+(?:\.\d+)?)")


def summarize_ebur128(text: str) -> str:
    """Reduce loudness metadata dump into a short summary for the LLM prompt."""
    values = [float(v) for v in _M_LUFS_RE.findall(text)]
    if not values:
        return "no momentary loudness values found"
    return (
        f"momentary loudness samples={len(values)} min={min(values):.1f} "
        f"max={max(values):.1f} avg={sum(values) / len(values):.1f} LUFS"
    )


def analyze(root: Path, account: str, season: str, force: bool) -> int:
    ffmpeg_tools.ensure_available()
    cfg = load_season_config(root, account, season)
    dirs = season_dirs(root, account, season)
    song = dirs["audio"] / cfg.song_file
    if not song.is_file():
        msg = f"source song not found: {song}"
        raise ConfigError(msg)
    project = config.load_project_config(root)
    llm = project.llm
    total = ffmpeg_tools.probe_duration(song)
    log.info("song: %s duration=%.1fs", song, total)

    insights_path = dirs["analysis"] / "insights.json"
    fresh = (
        not force
        and insights_path.is_file()
        and insights_path.stat().st_mtime >= song.stat().st_mtime
    )

    if fresh:
        log.info("reusing %s (newer than source audio; --force to redo)", insights_path.name)
        insights = _load_json_object(insights_path)
    else:
        ffmpeg_tools.spectrogram(song, dirs["analysis"] / "spec_full.png")
        loudness = ffmpeg_tools.loudnorm(song)
        config.save_json(dirs["analysis"] / "loudnorm.json", loudness)
        (dirs["analysis"] / "ebur128.txt").write_text(ffmpeg_tools.ebur128(song), encoding="utf-8")
        ebur128_text = (dirs["analysis"] / "ebur128.txt").read_text(encoding="utf-8")
        prompt = (
            f"Song name: {cfg.song}. Duration: {total:.1f}s.\n"
            f"Loudness measurement JSON: {json.dumps(loudness)}\n"
            f"Loudness summary: {summarize_ebur128(ebur128_text)}\n"
            "The attached image is the full-track spectrogram.\n"
            "Describe genre, mood, tempo, key, energy, and notable sections/transitions."
        )
        insights = llm_tools.chat_json(
            llm,
            INSIGHTS_SYSTEM,
            prompt,
            validate=validate_insights,
            images=[dirs["analysis"] / "spec_full.png"],
            capture=dirs["analysis"],
        )
        config.save_json(insights_path, insights)
        log.info("insights: %s", insights_path)

    episodes_data = _load_or_request_episodes(cfg, dirs, song, insights, total, llm, fresh, force)
    if episodes_data is None:
        return 0
    _extract_episodes(cfg, dirs, song, episodes_data)
    return 0


def _load_json_object(path: Path) -> dict[str, Any]:
    """json.loads with a ConfigError wrapper instead of a raw traceback."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"invalid JSON in {path}: {exc} (re-run with --force to regenerate)"
        raise ConfigError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{path}: expected a JSON object"
        raise ConfigError(msg)
    return data


def _load_or_request_episodes(
    cfg: Any,
    dirs: dict[str, Path],
    song: Path,
    insights: dict[str, Any],
    total: float,
    llm: Any,
    fresh: bool,
    force: bool,
) -> list[dict[str, Any]] | None:
    episodes_path = dirs["analysis"] / "episodes.json"
    if fresh and episodes_path.is_file() and not force:
        log.info("reusing %s", episodes_path.name)
        existing = _load_json_object(episodes_path)["episodes"]
        if isinstance(existing, list) and existing:
            return existing
        log.warning("%s: unusable entries; re-requesting", episodes_path.name)
    prompt = (
        f"Track duration: {total:.1f}s. Insights: {json.dumps(insights)}.\n"
        f"Pick {cfg.episode_count} episode segments of about {cfg.episode_duration:.0f}s each "
        f"(approximate, the most engaging parts). Segments must not overlap.\n"
        'Reply: {"episodes": [{"start": <seconds>, "end": <seconds>}, ...]}'
    )
    spans = llm_tools.chat_json(
        llm,
        EPISODES_SYSTEM,
        prompt,
        validate=lambda data: validate_episodes(
            data, total, cfg.episode_count, cfg.episode_duration
        ),
        capture=dirs["analysis"],
    )
    entries: list[dict[str, Any]] = []
    for index, (start, end) in enumerate(spans, start=1):
        ep = config.episode_id(index)
        out, tc = new_episode_file(dirs["audio"], ep, start, end)
        entry = {"id": ep, "start": start, "end": end, "file": out.name, "timecode": tc}
        entries.append(entry)
    # prune segment files from a previous episode selection so find_segment
    # glob fallbacks can't pick stale spans (eNN- prefix only: never the song copy)
    keep = {entry["file"] for entry in entries}
    for stale in dirs["audio"].glob("e[0-9][0-9]-*.mp3"):
        if stale.name not in keep:
            stale.unlink()
            log.info("pruned stale segment %s", stale.name)
    config.save_json(episodes_path, {"version": config.CONFIG_VERSION, "episodes": entries})
    log.info("episodes: %s", episodes_path)
    return entries


def _extract_episodes(
    cfg: Any, dirs: dict[str, Path], song: Path, entries: list[dict[str, Any]]
) -> None:
    for entry in entries:
        out = dirs["audio"] / entry["file"]
        if out.is_file():
            log.info("skip existing %s", out.name)
            continue
        start, end = float(entry["start"]), float(entry["end"])
        ffmpeg_tools.extract_segment(song, out, start, end)
        actual = ffmpeg_tools.probe_duration(out)
        if abs(actual - (end - start)) > DRIFT_WARN_SECONDS:
            log.warning(
                "%s: stream-copy drift: actual %.1fs vs requested %.1fs",
                out.name,
                actual,
                end - start,
            )
        log.info("extracted %s (%.1fs)", out.name, actual)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials audio", description="Analyze season audio")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--force", action="store_true", help="redo all analysis artifacts")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return analyze(
            Path(args.project_root), args.account, config.validate_season(args.season), args.force
        )
    except (ConfigError, ffmpeg_tools.FfmpegError, llm_tools.LlmError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
