"""Workflow 2 - analyze audio (docs/PLAN-1.md phase D).

Generates spectrogram + loudness telemetry, asks the LLM for insights and
per-episode timecodes, saves insights.json/episodes.json, and stream-copies
each episode segment. Idempotent: reuse artifacts newer than the source audio,
`--force` redoes everything. Run: `python -m app.analyze` or `socials audio`.
"""

from __future__ import annotations

import argparse
import hashlib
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

SONG_SHA_NAME = "song.sha256"  # sidecar recording which song the analysis describes

INSIGHTS_SYSTEM = (
    "You are a music analyst. Reply with strict JSON only, no prose."
    " Keys: genre (string), mood (string), tempo_bpm (number), key (string),"
    " energy (number 0-10), sections (array of {label, start, end} objects"
    " describing notable sections or transitions; start/end are seconds with"
    " up to 2 decimal places, e.g. 63.48)."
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


_M_LUFS_RE = re.compile(r"M:\s*(-?\d+(?:\.\d+)?)")


def summarize_ebur128(text: str) -> str:
    """Reduce loudness metadata dump into a short summary for the LLM prompt."""
    values = [float(v) for v in _M_LUFS_RE.findall(text)]
    if not values:
        return "no momentary loudness values found"
    return (
        f"momentary loudness samples={len(values)} min={min(values):.1f} "
        f"max={max(values):.1f} avg={sum(values) / len(values):.1f} LUFS"
    )


def song_sha(path: Path) -> str:
    """sha256 of the song file bytes (analysis staleness key)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fmt_mmss(seconds: Any) -> str:
    """Seconds as mm:ss.cc, tolerating missing/junk values from LLM output."""
    if not isinstance(seconds, (int, float)):
        return "?"
    centis = round((seconds % 1) * 100)
    if centis == 100:  # 59.9997 rounds up; keep it inside the same minute
        centis = 99
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}.{centis:02d}"


def _log_insights(insights: dict[str, Any]) -> None:
    """Log what the LLM concluded from the audio so the run stays transparent."""
    # long free-text values go in quotes so field boundaries are unambiguous
    log.info(
        "insights: genre='%s' mood='%s' key='%s' tempo=%sbpm energy=%s",
        insights.get("genre", "?"),
        insights.get("mood", "?"),
        insights.get("key", "?"),
        insights.get("tempo_bpm", "?"),
        insights.get("energy", "?"),
    )
    sections = insights.get("sections")
    if isinstance(sections, list):
        for section in sections:
            if isinstance(section, dict):
                log.info(
                    'section start=%s end=%s label="%s"',
                    _fmt_mmss(section.get("start")),
                    _fmt_mmss(section.get("end")),
                    section.get("label", "?"),
                )


def _analysis_is_fresh(analysis_dir: Path, song: Path, force: bool) -> bool:
    """True only when the recorded song sha matches the current song file.

    Content-based, so a re-init that swapped in a different song (even with an
    older mtime) is correctly detected as stale.
    """
    if force:
        return False
    sha_path = analysis_dir / SONG_SHA_NAME
    insights_path = analysis_dir / "insights.json"
    if not sha_path.is_file() or not insights_path.is_file():
        return False
    return sha_path.read_text(encoding="utf-8").strip() == song_sha(song)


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
    log.info('song: audio="%s" duration=%.1fs', song, total)
    tags = ffmpeg_tools.probe_tags(song)
    if tags:
        log.info("song tags: %s", ", ".join(f"{k}='{v}'" for k, v in tags.items()))

    insights_path = dirs["analysis"] / "insights.json"
    fresh = _analysis_is_fresh(dirs["analysis"], song, force)

    if fresh:
        log.info('reusing insights="%s" (song sha matches; --force to redo)', insights_path.name)
        insights = _load_json_object(insights_path)
        _log_insights(insights)
    else:
        if (
            not _analysis_is_fresh(dirs["analysis"], song, force=False)
            and (dirs["analysis"] / "insights.json").is_file()
        ):
            log.info("song changed since last analysis; regenerating")
        analysis = dirs["analysis"]
        ffmpeg_tools.spectrogram(song, analysis / "spec_full.png")
        ffmpeg_tools.cqt_spectrogram(song, analysis / "spec_cqt.png")
        ffmpeg_tools.waveform(song, analysis / "wave.png")
        ffmpeg_tools.spectrogram(
            song,
            analysis / "spec_side.png",
            color="fire",
            pre="pan=mono|c0=0.5*FL-0.5*FR,",
        )
        loudness = ffmpeg_tools.loudnorm(song)
        config.save_json(analysis / "loudnorm.json", loudness)
        measure = ffmpeg_tools.ebur128(song)
        ebur128_text = str(measure.pop("raw", ""))
        (analysis / "ebur128.txt").write_text(ebur128_text, encoding="utf-8")
        measure_sans_raw = dict(measure)
        telemetry = {
            "phase_correlation": ffmpeg_tools.aphasemeter(song),
            "time_domain": ffmpeg_tools.astats_summary(song),
            "spectral": ffmpeg_tools.spectral_stats(song),
        }
        (analysis / "telemetry.txt").write_text(
            "\n".join(f"[{name}]\n{text}" for name, text in telemetry.items()), encoding="utf-8"
        )
        telemetry_lines = "\n".join(f"  {name}: {text.strip()}" for name, text in telemetry.items())
        tag_line = (
            ", ".join(f"{k}={v}" for k, v in tags.items()) if tags else "none (untagged file)"
        )
        prompt = (
            f"Song name: {cfg.song}. Duration: {total:.1f}s.\n"
            f"Embedded file metadata (may be wrong or misleading; trust your "
            f"analysis of the audio over it): {tag_line}\n"
            f"Loudness measurement: {json.dumps(measure_sans_raw)}\n"
            f"Loudness summary: {summarize_ebur128(ebur128_text)}\n"
            f"Stereo/spectral telemetry:\n{telemetry_lines}\n"
            "Attached images: linear spectrogram, constant-Q (pitch-aligned) spectrogram, "
            "L/R waveform envelope, side-only spectrogram.\n"
            "Describe genre, mood, tempo, key, energy, and notable sections/transitions."
        )
        insights = llm_tools.chat_json(
            llm,
            INSIGHTS_SYSTEM,
            prompt,
            validate=validate_insights,
            images=[
                analysis / "spec_full.png",
                analysis / "spec_cqt.png",
                analysis / "wave.png",
                analysis / "spec_side.png",
            ],
            capture=analysis,
        )
        config.save_json(insights_path, insights)
        (dirs["analysis"] / SONG_SHA_NAME).write_text(song_sha(song) + "\n", encoding="utf-8")
        log.info('insights saved: file="%s"', insights_path)
        _log_insights(insights)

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
        log.info('reusing episodes="%s"', episodes_path.name)
        existing = _load_json_object(episodes_path)["episodes"]
        if isinstance(existing, list) and existing:
            for entry in existing:
                if isinstance(entry, dict):
                    log.info(
                        'segment id=%s start=%s end=%s file="%s"',
                        entry.get("id", "?"),
                        _fmt_mmss(entry.get("start")),
                        _fmt_mmss(entry.get("end")),
                        entry.get("file", "?"),
                    )
            return existing
        log.warning("%s: unusable entries; re-requesting", episodes_path.name)
    prompt = (
        f"Track duration: {total:.2f}s. Insights: {json.dumps(insights)}.\n"
        f"Pick {cfg.episode_count} episode segments of about {cfg.episode_duration:.0f}s each "
        f"(the most engaging parts). Segments must not overlap.\n"
        "Reply with start/end in seconds with up to 2 decimal places (e.g. 63.48).\n"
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
        log.info(
            'segment id=%s start=%s end=%s file="%s" timecode=%s',
            ep,
            _fmt_mmss(start),
            _fmt_mmss(end),
            out.name,
            tc,
        )
    # prune segment files from a previous episode selection so find_segment
    # glob fallbacks can't pick stale spans (eNN- prefix only: never the song copy)
    keep = {entry["file"] for entry in entries}
    for stale in dirs["audio"].glob("e[0-9][0-9]-*.mp3"):
        if stale.name not in keep:
            stale.unlink()
            log.info('pruned stale segment file="%s"', stale.name)
    config.save_json(episodes_path, {"version": config.CONFIG_VERSION, "episodes": entries})
    log.info('episodes saved: file="%s"', episodes_path)
    return entries


def _extract_episodes(
    cfg: Any, dirs: dict[str, Path], song: Path, entries: list[dict[str, Any]]
) -> None:
    for entry in entries:
        out = dirs["audio"] / entry["file"]
        if out.is_file():
            log.info('skip existing file="%s"', out.name)
            continue
        start, end = float(entry["start"]), float(entry["end"])
        ffmpeg_tools.extract_segment(song, out, start, end)
        actual = ffmpeg_tools.probe_duration(out)
        if abs(actual - (end - start)) > DRIFT_WARN_SECONDS:
            log.warning(
                'file="%s": stream-copy drift: actual=%.1fs requested=%.1fs',
                out.name,
                actual,
                end - start,
            )
        log.info('extracted file="%s" duration=%.1fs', out.name, actual)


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
