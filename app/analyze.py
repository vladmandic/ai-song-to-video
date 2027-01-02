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
import subprocess
from bisect import bisect_left
from pathlib import Path
from typing import Any

import numpy as np

from app import config, music, progress
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, new_episode_file, season_dirs
from app.logger import log
from app.madmom import MADMOM_PATH, SONG_SHA_NAME
from app.madmom import artifact_is_fresh as _madmom_fresh
from app.madmom import load_artifact as _madmom_load

DURATION_TOLERANCE = 0.5  # episode duration is a target +/- 50%
DRIFT_WARN_SECONDS = 2.0
# episode boundaries are snapped to detected cut points when a cut lands within
# +/- SNAP_TOLERANCE of the LLM pick, so episodes start on energy/scene changes
# instead of mid-sample
SNAP_TOLERANCE = 0.3
_SCENE_CUT_THRESHOLD = 0.2  # scene-filter score for a hard cut; low enough to catch fades
_CUT_SAMPLE_RATE = 22050
_PTS_TIME_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")
_FRAME_RATE = 25.0  # fallback when r_frame_rate is unreadable

INSIGHTS_SYSTEM = (
    "You are a music analyst. Reply with strict JSON only, no prose."
    " Keys: genre (string), mood (string), tempo_bpm (number), key (string),"
    " energy (number 0-10), sections (array of {label, start, end} objects"
    " describing notable sections or transitions; start/end are seconds with"
    " up to 2 decimal places, e.g. 63.48), instrumentation (array of strings"
    " naming the instruments or instrument families you can actually hear),"
    " vocals (object {present: boolean, style: string}: voice character such"
    " as 'male lead vocal' or 'female choir'; empty style when absent),"
    " time_signature (string like '4/4' only when the beat grid is clearly"
    " periodic, otherwise 'unknown'), mix_character (short factual string"
    " about brightness, density and compression)."
    " Only claim what the attached spectrograms, waveform and loudness data"
    " support; answer 'unknown', empty arrays or false rather than guessing."
)
EPISODES_SYSTEM = "You are a music video editor choosing episode segments. Reply with strict JSON only."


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
    # Tier B fields are optional (older insight files stay valid); when
    # present they must have the shape the UI and generation prompts expect
    instrumentation = data.get("instrumentation")
    if instrumentation is not None and not (isinstance(instrumentation, list) and all(isinstance(item, str) for item in instrumentation)):
        msg = "insights 'instrumentation' must be an array of strings"
        raise ValueError(msg)
    vocals = data.get("vocals")
    if vocals is not None:
        if not isinstance(vocals, dict) or not isinstance(vocals.get("present"), bool):
            msg = "insights 'vocals' must be an object with a boolean 'present'"
            raise ValueError(msg)
        if not isinstance(vocals.get("style"), str):
            msg = "insights 'vocals.style' must be a string"
            raise ValueError(msg)
    for key in ("time_signature", "mix_character"):
        if data.get(key) is not None and not isinstance(data.get(key), str):
            msg = f"insights '{key}' must be a string"
            raise ValueError(msg)
    return data


def validate_episodes(data: Any, duration: float, count: int, target: float) -> list[tuple[float, float]]:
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
            msg = f"episode span [{start}, {end}] not near target {target:.1f}s (+/-{DURATION_TOLERANCE:.0%})"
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
    return f"momentary loudness samples={len(values)} min={min(values):.1f} max={max(values):.1f} avg={sum(values) / len(values):.1f} LUFS"


def _parse_telemetry_section(name: str, text: str) -> dict[str, Any]:
    """Pull numeric fields out of one telemetry.txt section into a dict."""
    result: dict[str, Any] = {}
    number = r"([-+]?\d+(?:\.\d+)?)"
    if name == "phase_correlation":
        for key in ("samples", "min", "max", "avg"):
            match = re.search(rf"{key}={number}", text)
            if match:
                value = float(match.group(1))
                result[key] = int(value) if key == "samples" else round(value, 3)
    elif name == "time_domain":
        for key in ("rms_level", "peak_level", "crest_factor", "flat_factor"):
            match = re.search(rf"{key}:\s*{number}", text)
            if match:
                result[f"{key}_db"] = float(match.group(1))
    elif name == "spectral":
        for key in ("centroid", "spread", "crest", "flux"):
            match = re.search(rf"{key}:\s*avg={number}\s*max={number}", text)
            if match:
                result[f"{key}_avg"] = float(match.group(1))
                result[f"{key}_max"] = float(match.group(2))
    return result


def _measured_section(analysis_dir: Path, song: Path, total: float, tags: dict[str, str]) -> dict[str, Any]:
    """Deterministic measurement facts merged into insights.json.

    Reads the loudness/telemetry artifacts already on disk and runs the
    spectral-flux onset detection once; nothing here is a guess, so nothing
    is asked of the LLM. Missing artifacts simply omit their sub-section.
    """
    measured: dict[str, Any] = {"duration_s": round(total, 2)}
    if tags:
        measured["tags"] = dict(tags)
    loudnorm_path = analysis_dir / "loudnorm.json"
    if loudnorm_path.is_file():
        try:
            loudnorm_data = json.loads(loudnorm_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            loudnorm_data = None
        if isinstance(loudnorm_data, dict):
            measured["loudnorm"] = loudnorm_data
    ebur_path = analysis_dir / "ebur128.txt"
    if ebur_path.is_file():
        values = [float(v) for v in _M_LUFS_RE.findall(ebur_path.read_text(encoding="utf-8"))]
        if values:
            measured["momentary_lufs"] = {
                "samples": len(values),
                "min": round(min(values), 1),
                "max": round(max(values), 1),
                "avg": round(sum(values) / len(values), 1),
            }
    telemetry_path = analysis_dir / "telemetry.txt"
    if telemetry_path.is_file():
        text = telemetry_path.read_text(encoding="utf-8")
        for name in ("phase_correlation", "time_domain", "spectral"):
            match = re.search(rf"\[{name}\]\n(.*?)(?=\n\[|\Z)", text, re.S)
            if match:
                parsed = _parse_telemetry_section(name, match.group(1))
                if parsed:
                    measured[name] = parsed
    try:
        cuts = detect_audio_cuts(song)
    except subprocess.SubprocessError as exc:
        log.warning("Audio: onset detection failed audio='%s' error='%s'", song.name, exc)
        cuts = []
    if cuts and total > 0:
        measured["onsets"] = {
            "count": len(cuts),
            "per_minute": round(len(cuts) / (total / 60), 1),
            "points": [round(cut, 2) for cut in cuts],
        }
    try:
        music_data = music.analyze_song(song)
    except (subprocess.SubprocessError, ValueError) as exc:
        log.warning("Audio: music analysis failed audio='%s' error='%s'", song.name, exc)
        music_data = None
    if music_data:
        measured["music"] = music_data
    return measured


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
        "Audio: insights genre='%s' mood='%s' key='%s' tempo=%sbpm energy='%s'",
        insights.get("genre", "?"),
        insights.get("mood", "?"),
        insights.get("key", "?"),
        insights.get("tempo_bpm", "?"),
        insights.get("energy", "?"),
    )
    vocals = insights.get("vocals")
    if isinstance(vocals, dict):
        log.info(
            "Audio: insights vocals present=%s style='%s' time_signature='%s' mix='%s'",
            vocals.get("present"),
            vocals.get("style", ""),
            insights.get("time_signature", "?"),
            insights.get("mix_character", "?"),
        )
    instrumentation = insights.get("instrumentation")
    if isinstance(instrumentation, list) and instrumentation:
        log.info("Audio: insights instrumentation='%s'", ", ".join(instrumentation))
    measured = insights.get("measured")
    if isinstance(measured, dict):
        onsets = measured.get("onsets")
        if isinstance(onsets, dict):
            log.info("Audio: measured onsets=%s per_minute=%s", onsets.get("count"), onsets.get("per_minute"))
        music_data = measured.get("music")
        if isinstance(music_data, dict):
            key = music_data.get("key")
            if isinstance(key, dict):
                log.info(
                    "Audio: measured key='%s' scale='%s' salience=%s runner_up='%s' runner_up_salience=%s",
                    key.get("note"),
                    key.get("scale"),
                    key.get("salience"),
                    key.get("runner_up", "?"),
                    key.get("runner_up_salience", "?"),
                )
            bass = music_data.get("bass")
            if isinstance(bass, list) and bass:
                pcs = sorted({str(item.get("pitch_class")) for item in bass if isinstance(item, dict)})
                log.info("Audio: measured bass pitch classes='%s'", ", ".join(pcs))
    sections = insights.get("sections")
    if isinstance(sections, list):
        for section in sections:
            if isinstance(section, dict):
                log.info(
                    "Audio: section start=%s end=%s label='%s'",
                    _fmt_mmss(section.get("start")),
                    _fmt_mmss(section.get("end")),
                    section.get("label", "?"),
                )


def _audio_cuts_from_samples(samples: np.ndarray) -> list[float]:
    """Peak-pick onset times (seconds) from decoded float samples.

    Computes per-frame magnitude spectra, half-wave-rectified spectral flux,
    and peak-picks above an adaptive threshold. Near-duplicate peaks within
    250 ms are collapsed.
    """
    frame, hop = 1024, 512
    if samples.size < 2 * frame:
        return []
    frame, hop = 1024, 512
    n_frames = 1 + (samples.size - frame) // hop
    if n_frames < 2:
        return []
    window = np.hanning(frame)
    mags = np.empty((n_frames, frame // 2 + 1))
    for i in range(n_frames):
        chunk = samples[i * hop : i * hop + frame] * window
        mags[i] = np.abs(np.fft.rfft(chunk))
    flux = np.maximum(np.diff(mags, axis=0), 0.0).sum(axis=1)
    if flux.size == 0:
        return []
    normalized = flux / (float(flux.mean()) + 1e-9)
    threshold = max(float(np.median(normalized)) + 2.0 * float(np.std(normalized)), 1.5)
    min_gap = 0.25  # don't stack near-duplicate onsets
    times: list[float] = []
    for index in range(1, flux.size - 1):
        if flux[index] >= threshold and flux[index] >= flux[index - 1] and flux[index] > flux[index + 1]:
            t = index * hop / _CUT_SAMPLE_RATE
            if not times or t - times[-1] >= min_gap:
                times.append(round(t, 3))
    return times


def detect_audio_cuts(path: Path) -> list[float]:
    """Onset/cut points (seconds) from spectral-flux peaks in the audio.

    Decodes mono 22.05 kHz float samples and delegates to
    _audio_cuts_from_samples.
    """
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-ac",
        "1",
        "-ar",
        str(_CUT_SAMPLE_RATE),
        "-f",
        "f32le",
        "-",
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True)
    return _audio_cuts_from_samples(np.frombuffer(proc.stdout, dtype="<f4"))


def video_cuts_from_samples(samples: np.ndarray, frame_rate: float) -> list[float]:
    """Cut points (seconds) from decoded video frames: frame-difference peaks.

    Computes the mean absolute difference between consecutive frames and
    peak-picks above median + 2 sigma - the same adaptive scheme as audio
    onsets. Used when the season started from a video, so episode segments
    (cut from the video) can land on real scene changes.
    """
    if samples.shape[0] < 3:
        return []
    # mean absolute difference between consecutive frames (time axis)
    diff = np.abs(np.diff(samples.astype(np.float32, copy=False), axis=0)).mean(axis=1)
    if diff.size == 0:
        return []
    # absolute floor (gray levels of mean diff): a near-static video has
    # sigma ~ 0 from encoder noise, and a pure adaptive threshold would then
    # peak-pick every noise frame as a cut
    threshold = max(float(np.median(diff)) + 2.0 * float(np.std(diff)), 1.0)
    times: list[float] = []
    for index in range(1, diff.size - 1):
        if diff[index] >= threshold and diff[index] >= diff[index - 1] and diff[index] > diff[index + 1]:
            t = (index + 1) / frame_rate
            if not times or t - times[-1] >= 0.25:
                times.append(round(t, 3))
    return times


def detect_scene_cuts(video: Path) -> list[float]:
    """Cut points (seconds) via ffmpeg scene detection (legacy; kept for manual picks)."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video),
        "-vf",
        f"select='gt(scene,{_SCENE_CUT_THRESHOLD})',metadata=print:file=-",
        "-an",  # scene cuts are video-only; skip audio decode
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return sorted(float(m) for m in _PTS_TIME_RE.findall(proc.stdout))


def _cut_points(cfg: Any, dirs: dict[str, Path], song: Path, video_only: bool = False) -> list[float]:
    """Candidate cut points for episode boundaries.

    Video sources (seasons that started from a video) are decoded frame-wise
    for scene changes, because their episode segments are cut from the video,
    not the song; audio onsets are merged in unless video_only. Failures on
    either source are non-fatal.
    """
    video_src = dirs["audio"] / cfg.video_file if getattr(cfg, "video_file", "") else None
    cuts: list[float] = []
    if video_src is not None and video_src.is_file():
        try:
            # decode tiny grayscale frames at the native frame rate so cut
            # times map 1:1 onto the video timeline
            frame_rate = ffmpeg_tools.probe_frame_rate(video_src) or _FRAME_RATE
            cmd = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(video_src),
                "-vf",
                "scale=64:64",  # fixed frame size: 64*64 gray bytes per frame
                "-r",
                f"{frame_rate:g}",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "-",
            ]
            proc = subprocess.run(cmd, check=True, capture_output=True)
            pixels = np.frombuffer(proc.stdout, dtype=np.uint8)
            frame_size = 64 * 64
            frames = pixels.size // frame_size
            samples = pixels[: frames * frame_size].reshape(frames, frame_size)
            cuts = video_cuts_from_samples(samples, frame_rate)
        except (subprocess.SubprocessError, ffmpeg_tools.FfmpegError, OSError) as exc:
            # FfmpegError matters: probe_frame_rate raises it (a plain
            # Exception, not a SubprocessError), and the docstring promises an
            # undecodable video degrades instead of killing the whole run
            log.warning(
                "Audio: scene detection failed video='%s' error='%s' stderr='%s'",
                video_src.name,
                exc,
                (getattr(exc, "stderr", "") or "").strip()[-200:],
            )
        if cuts:
            log.info("Audio: scene cuts detected video='%s' count=%d", video_src.name, len(cuts))
    if not video_only:
        try:
            # merge with audio onsets: scene cuts stay sparse, onsets supply the
            # high-energy candidates in between; snapping picks the nearest
            cuts.extend(sorted(set(detect_audio_cuts(song))))
        except subprocess.SubprocessError as exc:
            log.warning(
                "Audio: onset detection failed audio='%s' error='%s' stderr='%s'",
                song.name,
                exc,
                (getattr(exc, "stderr", "") or "").strip()[-200:],
            )
        # merge in the madmom beat grid when present; bars are merged only when
        # the grid looks musically plausible, otherwise onsets-only snapping
        # stays in charge (see _beat_snap)
        grid = load_madmom_beats(dirs, song)
        if grid:
            beats = [float(b) for b in (grid.get("beats") or [])]
            cuts.extend(beats)
            log.info("Audio: madmom merged beats=%d into cut points", len(beats))
    cuts = sorted(set(cuts))
    log.info("Audio: cut points count=%d", len(cuts))
    return cuts


def _open_first_episode(cut_points: list[float], spans: list[tuple[float, float]], target_duration: float) -> None:
    """Pull a near-0 first-episode start back to 0 so the song opens the season.

    Only when a detected cut at/below the current start confirms a real
    transition (or the start is already ~0): never invents a head start
    longer than the +/-50% duration tolerance allows.
    """
    start, end = spans[0]
    # require a cut within the pull-back window: an onset far BELOW the start
    # says nothing about the transition the LLM actually picked, so it must not
    # "confirm" extending the first episode all the way to 0
    window_lo = start - 0.5 * target_duration
    confirmed = any(window_lo <= cut <= start for cut in cut_points)
    if start <= 0.3 or not confirmed:
        return
    if end - 0.0 > 1.5 * target_duration:
        log.info(
            "Audio: first episode kept start='%s' opening at 0 would exceed duration tolerance",
            _fmt_mmss(start),
        )
        return
    log.info("Audio: first episode extended start='%s' to 00:00.00", _fmt_mmss(start))
    spans[0] = (0.0, end)


def tile_episodes(cut_points: list[float], count: int, target_duration: float, total: float) -> list[tuple[float, float]]:
    """Contiguous spans covering [0, total]: count episodes of
    total / count seconds each, boundaries moved to the nearest detected cut.

    Each move must keep the neighboring episodes within the +/-50% duration
    tolerance, otherwise the even grid stands. Cuts are used in sorted order;
    the result is monotonic, non-overlapping and gapless.
    """
    if count < 1:
        return []
    if count == 1:
        return [(0.0, total)]
    step = total / count
    bounds: list[float] = []
    prev = 0.0
    for index in range(1, count):
        ideal = index * step
        cut: float | None = None
        for candidate in cut_points:
            lo = (index - 1) * step + 0.5 * target_duration
            hi = index * step + 0.5 * target_duration
            if not lo <= candidate <= hi:
                continue
            # boundaries must stay strictly increasing: when step < target the
            # snap windows of adjacent boundaries touch, and one cut picked by
            # both would produce a zero-length episode
            if candidate <= prev:
                continue
            # episode before the boundary must stay within tolerance
            if candidate - (index - 1) * step > 1.5 * target_duration:
                continue
            # episode after the boundary must stay within tolerance
            if ideal - candidate > 1.5 * target_duration:
                continue
            if cut is None or abs(candidate - ideal) < abs(cut - ideal):
                cut = candidate
        if cut is None:
            bounds.append(ideal)
        else:
            # per-boundary chatter stays at DEBUG: with ~20+ episodes it is a
            # wall of near-identical lines; the saved episodes.json is the record
            log.debug("Audio: snapped boundary='%s' to='%s' kind='cut point'", _fmt_mmss(ideal), _fmt_mmss(cut))
            bounds.append(cut)
        prev = bounds[-1]
    return [(0.0, bounds[0]), *itertools.pairwise(bounds), (bounds[-1], total)]


def snap_to_beats(
    spans: list[tuple[float, float]],
    target_duration: float,
    beats: list[float],
    bars: list[float],
    use_bars: bool,
) -> tuple[list[tuple[float, float]], int]:
    """Prefer madmom downbeat/bar starts over raw LLM picks when available.

    A start snaps to the nearest *bar boundary* (when *use_bars*) or beat
    within the same +/- SNAP_TOLERANCE window as snap_to_cuts, guarded by the
    same overlap and +/-50% duration-tolerance constraints, so snapped spans
    stay valid under validate_episodes. Returns (spans, snaps-applied).
    """
    grid = bars if (use_bars and bars) else beats
    if not grid:
        return spans, 0
    window = SNAP_TOLERANCE * target_duration
    result: list[tuple[float, float]] = []
    prev_end = float("-inf")
    snaps = 0
    for start, end in spans:
        index = bisect_left(grid, start)
        candidates = [grid[j] for j in (index - 1, index) if 0 <= j < len(grid)]
        cut: float | None = None
        for candidate in candidates:
            if not start - window <= candidate <= start + window or candidate <= prev_end:
                continue
            if not 0.5 * target_duration <= end - candidate <= 1.5 * target_duration:
                continue
            if cut is None or abs(candidate - start) < abs(cut - start):
                cut = candidate
        if cut is None:
            result.append((start, end))
            prev_end = end
            continue
        log.debug(
            "Audio: snapped start='%s' to='%s' kind='%s'",
            _fmt_mmss(start),
            _fmt_mmss(cut),
            "bar boundary" if use_bars and bars else "beat",
        )
        result.append((cut, end))
        prev_end = end
        snaps += 1
    return result, snaps


def load_madmom_beats(dirs: dict[str, Path], song: Path) -> dict[str, Any]:
    """Beat-grid telemetry for snapping, or {} for fallback.

    Reads the `socials madmom` artifact when present and its recorded song sha
    matches the current song; otherwise returns empty and callers keep the
    scene-cut/onset snapping behavior.
    """
    path = dirs["analysis"] / MADMOM_PATH
    if not _madmom_fresh(path, song, force=False):
        return {}
    data = _madmom_load(path)
    if data is None:
        log.warning("Audio: madmom artifact='%s' failed validation; ignoring", path.name)
        return {}
    return data


def snap_to_cuts(cut_points: list[float], spans: list[tuple[float, float]], target_duration: float) -> list[tuple[float, float]]:
    """Move each episode start to the nearest detected cut point within
    +/- SNAP_TOLERANCE of target duration.

    A candidate is rejected when it would overlap the previous episode or push
    the resulting span outside the +/-50% duration tolerance, so the snapped
    spans stay valid under validate_episodes.
    """
    result: list[tuple[float, float]] = []
    prev_end = float("-inf")
    # the snap window is +/- SNAP_TOLERANCE of the episode duration, constant
    # across the track (a start-relative window would widen with song position)
    window = SNAP_TOLERANCE * target_duration
    for start, end in spans:
        cut: float | None = None
        lo = start - window
        hi = start + window
        for candidate in cut_points:
            if not lo <= candidate <= hi or candidate <= prev_end:
                continue
            if not 0.5 * target_duration <= end - candidate <= 1.5 * target_duration:
                continue
            if cut is None or abs(candidate - start) < abs(cut - start):
                cut = candidate
        if cut is not None:
            log.debug("Audio: snapped start='%s' to='%s' kind='cut point'", _fmt_mmss(start), _fmt_mmss(cut))
        result.append((cut if cut is not None else start, end))
        prev_end = end
    return result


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
    # when the season started from a video, episode segments are cut from it:
    # coverage is measured over the video, not the (possibly shorter) song
    video_path = dirs["audio"] / cfg.video_file if getattr(cfg, "video_file", "") and (dirs["audio"] / cfg.video_file).is_file() else None
    media = video_path if video_path is not None else song
    video_only = video_path is not None and getattr(cfg, "auto_episodes", False)
    project = config.load_project_config(root)
    llm = project.llm
    total = ffmpeg_tools.probe_duration(media)
    log.info("Audio: song file='%s' duration=%.1fs", media.name, total)
    tags = ffmpeg_tools.probe_tags(song)
    if tags:
        log.info("Audio: song tags='%s'", ", ".join(f"{k}='{v}'" for k, v in tags.items()))

    insights_path = dirs["analysis"] / "insights.json"
    fresh = _analysis_is_fresh(dirs["analysis"], song, force)
    # three progress steps: measurements, insights, episode split/extraction
    steps = 3
    done = 0
    did_work = False  # any generated artifact; an all-reused pass exits EXIT_REUSED
    progress.begin(steps, "song analysis")

    if fresh:
        log.info("Audio: reusing insights='%s' song sha matches", insights_path.name)
        insights = _load_json_object(insights_path)
        done += 1
        progress.report(done, steps, "measurements cached")
        if "measured" not in insights:
            insights["measured"] = _measured_section(dirs["analysis"], song, total, tags)
            config.save_json(insights_path, insights)
            did_work = True
            log.info("Audio: backfilled measured section into='%s'", insights_path.name)
        measured = insights.get("measured")
        if isinstance(measured, dict) and "music" not in measured:
            try:
                music_data = music.analyze_song(song)
            except (subprocess.SubprocessError, ValueError) as exc:
                log.warning("Audio: music analysis failed audio='%s' error='%s'", song.name, exc)
                music_data = None
            if music_data:
                measured["music"] = music_data
                config.save_json(insights_path, insights)
                did_work = True
                log.info("Audio: backfilled measured.music into='%s'", insights_path.name)
        _log_insights(insights)
    else:
        did_work = True
        if not _analysis_is_fresh(dirs["analysis"], song, force=False) and (dirs["analysis"] / "insights.json").is_file():
            log.info("Audio: song changed since last analysis; regenerating")
        analysis = dirs["analysis"]
        ffmpeg_tools.spectrogram(song, analysis / "spec_full.png")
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
        (analysis / "telemetry.txt").write_text("\n".join(f"[{name}]\n{text}" for name, text in telemetry.items()), encoding="utf-8")
        done += 1
        progress.report(done, steps, "measurements")
        telemetry_lines = "\n".join(f"  {name}: {text.strip()}" for name, text in telemetry.items())
        tag_line = ", ".join(f"{k}={v}" for k, v in tags.items()) if tags else "none (untagged file)"
        prompt = (
            f"Song name: {cfg.song}. Duration: {total:.1f}s.\n"
            f"Embedded file metadata (may be wrong or misleading; trust your "
            f"analysis of the audio over it): {tag_line}\n"
            f"Loudness measurement: {json.dumps(measure_sans_raw)}\n"
            f"Loudness summary: {summarize_ebur128(ebur128_text)}\n"
            f"Stereo/spectral telemetry:\n{telemetry_lines}\n"
            "Attached images: linear spectrogram, L/R waveform envelope,"
            " side-only spectrogram. Key/pitch facts are already computed in"
            " the measured music data - report them as your key field rather"
            " than re-deriving them from the images.\n"
            "Describe genre, mood, tempo, key, energy, notable sections/transitions, "
            "instrumentation, vocals, time signature, and mix character. Only claim what "
            "the attached evidence supports."
        )
        insights = llm_tools.chat_json(
            llm,
            INSIGHTS_SYSTEM,
            prompt,
            validate=validate_insights,
            images=[
                analysis / "spec_full.png",
                analysis / "wave.png",
                analysis / "spec_side.png",
            ],
            capture=analysis,
        )
        insights["measured"] = _measured_section(analysis, song, total, tags)
        config.save_json(insights_path, insights)
        (dirs["analysis"] / SONG_SHA_NAME).write_text(song_sha(song) + "\n", encoding="utf-8")
        log.info("Audio: insights saved file='%s'", insights_path)
        _log_insights(insights)
    done += 1
    progress.report(done, steps, "insights")

    # every path through _load_or_request_episodes yields a plan (the stored one
    # re-snapped, a fresh tiling, or a fresh LLM selection): there is no "cached,
    # nothing to do" outcome to short-circuit on
    episode_plan, plan_worked = _load_or_request_episodes(cfg, dirs, song, insights, total, llm, fresh, force, video_only)
    extracted = _extract_episodes(cfg, dirs, song, episode_plan)
    did_work = did_work or plan_worked or extracted > 0
    progress.report(steps, steps, "episodes")
    return config.EXIT_REUSED if not did_work else 0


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


def _beat_snap(cfg: Any, spans: list[tuple[float, float]], grid: dict[str, Any]) -> list[tuple[float, float]]:
    """Snap episode starts onto the madmom beat/bar grid; no-op without it.

    Bar boundaries are preferred over raw beats only when the grid looks
    musically plausible (>= 4 downbeats, ~1:1 bpm-consistent bar length, and
    a beat-per-minute-derived bar length close to the measured one); otherwise
    the fallback grid is the beats themselves.
    """
    beats = [float(b) for b in (grid.get("beats") or [])]
    bars = [float(b) for b in (grid.get("downbeats") or [])]
    if not beats:
        return spans
    bar_length = float(grid.get("bar_length_sec") or 0.0)
    beats_per_bar = int(grid.get("beats_per_bar") or 0)
    bpm = float(grid.get("bpm") or 0.0)
    # prefer bar boundaries only when the grid looks musically plausible:
    # >= 4 downbeats, a measured bar length consistent with bpm x beats_per_bar,
    # and more bars than beats consumed
    expected_bar = 60.0 / bpm * beats_per_bar if bpm > 0 and beats_per_bar > 0 else 0.0
    usable_bars = len(bars) >= 4 and beats_per_bar in (2, 3, 4, 6, 9, 12) and bar_length > 0 and expected_bar > 0 and abs(bar_length - expected_bar) <= 0.05 and len(bars) < len(beats)
    spans, snaps = snap_to_beats(spans, cfg.episode_duration, beats, bars, use_bars=usable_bars)
    if snaps:
        log.info("Audio: madmom snapped episode starts=%d onto the beat grid", snaps)
    return spans


def _usable_episode(entry: Any) -> bool:
    """A stored episode entry is reusable only with a valid id + numeric spans.

    Hand-edited or partially-written episodes.json files (null/missing
    start/end, stringified numbers, bad ids) make the whole file unusable so
    the run falls back to re-requesting instead of crashing mid-rewrite.
    """
    if not isinstance(entry.get("id"), str):
        return False
    try:
        config.validate_episode(entry["id"])
    except ConfigError:
        return False
    for key in ("start", "end"):
        value = entry.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
    return True


def _load_or_request_episodes(
    cfg: Any,
    dirs: dict[str, Path],
    song: Path,
    insights: dict[str, Any],
    total: float,
    llm: Any,
    fresh: bool,
    force: bool,
    video_only: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """The episode plan, plus whether the plan itself counted as work
    (re-tiled, re-snapped, or LLM-selected - a pure reuse returns False)."""
    episodes_path = dirs["analysis"] / "episodes.json"
    if fresh and episodes_path.is_file() and not force:
        log.info("Audio: reusing episodes='%s'", episodes_path.name)
        existing = _load_json_object(episodes_path).get("episodes")
        if isinstance(existing, list) and existing and all(isinstance(entry, dict) and _usable_episode(entry) for entry in existing):
            # every stored entry carries a valid id + numeric span, so the
            # rewrite loop below can never half-apply (KeyError mid-rewrite)
            # and the strict zip of entries/snapped spans cannot desync
            # re-derive stored spans so cut-detection or snap-logic changes apply
            # even without --force (idempotent when spans already settled):
            # auto seasons re-tile the whole track; manual picks re-snap
            spans = [(float(entry["start"]), float(entry["end"])) for entry in existing]
            cut_points = _cut_points(cfg, dirs, song, video_only)
            if getattr(cfg, "auto_episodes", False) and len(spans) != cfg.episode_count:
                # the stored plan predates an episode_count change: no in-place
                # patch can resize it, so re-tile deterministically from scratch
                # (writes the new plan and prunes the stale segment files)
                tiles = tile_episodes(cut_points, cfg.episode_count, cfg.episode_duration, total)
                return _entries_from_spans(dirs, tiles, episodes_path), True
            if getattr(cfg, "auto_episodes", False):
                snapped = tile_episodes(cut_points, cfg.episode_count, cfg.episode_duration, total)
            else:
                snapped = snap_to_cuts(cut_points, spans, cfg.episode_duration)
                # beats from the madmom artifact may beat scene-cut snapping
                # where they land closer (no-op without a fresh artifact)
                grid = load_madmom_beats(dirs, song)
                if grid:
                    snapped = _beat_snap(cfg, snapped, grid)
                if snapped:
                    _open_first_episode(cut_points, snapped, cfg.episode_duration)
            changed = any(sa != sb for sa, sb in itertools.zip_longest(spans, snapped))
            if changed:
                for entry, (start, end) in zip(existing, snapped, strict=True):
                    entry["start"], entry["end"] = start, end
                    out, tc = new_episode_file(dirs["audio"], entry["id"], start, end)
                    entry["file"], entry["timecode"] = out.name, tc
                config.save_json(episodes_path, {"version": config.CONFIG_VERSION, "episodes": existing})
                existing = _resnap_cleanup(cfg, dirs, song, existing)
            for entry in existing:
                if isinstance(entry, dict):
                    log.info(
                        "Audio: segment id='%s' start=%s end=%s file='%s'",
                        entry.get("id", "?"),
                        _fmt_mmss(entry.get("start", 0.0)),
                        _fmt_mmss(entry.get("end", 0.0)),
                        entry.get("file", "?"),
                    )
            return existing, changed
        log.warning("Audio: file='%s' unusable entries; re-requesting", episodes_path.name)
    if getattr(cfg, "auto_episodes", False):
        # auto seasons tile the whole track deterministically: no LLM episode
        # selection, boundaries snapped to cut points, full start-to-end coverage
        cut_points = _cut_points(cfg, dirs, song, video_only)
        tiles = tile_episodes(cut_points, cfg.episode_count, cfg.episode_duration, total)
        return _entries_from_spans(dirs, tiles, episodes_path), True
    prompt = (
        f"Track duration: {total:.2f}s. Insights: {json.dumps(insights)}.\n"
        f"Pick {cfg.episode_count} episode segments of about {cfg.episode_duration:.0f}s each "
        f"(the most engaging parts). Segments must not overlap. The first episode "
        "must start at the beginning of the track: its start is 0.0 (or close "
        "to it, snapped to the first strong transition).\n"
        "Reply with start/end in seconds with up to 2 decimal places (e.g. 63.48).\n"
        'Reply: {"episodes": [{"start": <seconds>, "end": <seconds>}, ...]}'
    )
    spans = llm_tools.chat_json(
        llm,
        EPISODES_SYSTEM,
        prompt,
        validate=lambda data: validate_episodes(data, total, cfg.episode_count, cfg.episode_duration),
        capture=dirs["analysis"],
    )
    # nudge boundaries onto detected energy/scene changes within +/-30% so
    # episodes don't start mid high-energy sample; no-op when nothing found
    cut_points = _cut_points(cfg, dirs, song)
    if cut_points:
        spans = snap_to_cuts(cut_points, spans, cfg.episode_duration)
    # then prefer the madmom beat/bar grid when available; falls back silently
    grid = load_madmom_beats(dirs, song)
    if grid:
        spans = _beat_snap(cfg, spans, grid)
    _open_first_episode(cut_points, spans, cfg.episode_duration)
    return _entries_from_spans(dirs, spans, episodes_path), True


def _entries_from_spans(dirs: dict[str, Path], spans: list[tuple[float, float]], episodes_path: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for index, (start, end) in enumerate(spans, start=1):
        ep = config.episode_id(index)
        out, tc = new_episode_file(dirs["audio"], ep, start, end)
        entry = {"id": ep, "start": start, "end": end, "file": out.name, "timecode": tc}
        entries.append(entry)
        log.info(
            "Audio: segment id='%s' start=%s end=%s file='%s' timecode='%s'",
            ep,
            _fmt_mmss(start),
            _fmt_mmss(end),
            out.name,
            tc,
        )
    # prune segment files from a previous episode selection so find_segment
    # glob fallbacks can't pick stale spans (eNN- prefix only: never the song
    # copy); includes the video counterparts cut alongside the audio segments
    config.save_json(episodes_path, {"version": config.CONFIG_VERSION, "episodes": entries})
    _prune_stale_segments(dirs, entries)
    log.info("Audio: episodes saved file='%s'", episodes_path)
    return entries


def _prune_stale_segments(dirs: dict[str, Path], entries: list[dict[str, Any]]) -> None:
    # drop segment files from a previous episode selection so find_segment
    # glob fallbacks can't pick stale spans (eNN- prefix only: never the song
    # copy); includes video counterparts cut alongside the audio segments
    keep = {entry["file"] for entry in entries if entry.get("file")}
    keep |= {Path(name).with_suffix(".mp4").name for name in keep}
    for pattern in ("e[0-9][0-9]-*.mp3", "e[0-9][0-9]-*.mp4"):
        for stale in dirs["audio"].glob(pattern):
            if stale.name not in keep:
                stale.unlink()
                log.info("Audio: pruned stale segment='%s'", stale.name)


def _resnap_cleanup(cfg: Any, dirs: dict[str, Path], song: Path, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """After a reuse re-snap: extract newly named segments and prune the old
    ones. Segment extraction failures are non-fatal (the run retries later)."""
    for entry in entries:
        start, end = float(entry["start"]), float(entry["end"])
        out = dirs["audio"] / entry["file"]
        if out.is_file():
            continue
        try:
            ffmpeg_tools.extract_segment(song, out, start, end)
            log.info("Audio: extracted file='%s' duration=%.1fs", out.name, end - start)
        except (ffmpeg_tools.FfmpegError, OSError) as exc:
            log.warning("Audio: extract failed file='%s' error='%s'", out.name, exc)
    video_src = dirs["audio"] / cfg.video_file if getattr(cfg, "video_file", "") else None
    if video_src is not None and video_src.is_file():
        for entry in entries:
            start, end = float(entry["start"]), float(entry["end"])
            video_out = (dirs["audio"] / entry["file"]).with_suffix(".mp4")
            if video_out.is_file():
                continue
            try:
                ffmpeg_tools.extract_video_segment(video_src, video_out, start, end)
                log.info("Audio: extracted video file='%s'", video_out.name)
            except (ffmpeg_tools.FfmpegError, OSError) as exc:
                log.warning("Audio: video extract failed file='%s' error='%s'", video_out.name, exc)
    _prune_stale_segments(dirs, entries)
    return entries


def _extract_episodes(cfg: Any, dirs: dict[str, Path], song: Path, entries: list[dict[str, Any]]) -> int:
    """Cut the missing episode segments; returns how many were extracted."""
    # when the season started from a video, episode segments are cut from it
    # alongside the audio segments (same spans, same eNN-... name, .mp4)
    video_src = dirs["audio"] / cfg.video_file if getattr(cfg, "video_file", "") else None
    if video_src is not None and not video_src.is_file():
        log.warning("Audio: episode video missing video='%s'; skipping video segments", video_src)
        video_src = None
    extracted = 0
    for entry in entries:
        start, end = float(entry["start"]), float(entry["end"])
        out = dirs["audio"] / entry["file"]
        if out.is_file():
            log.info("Audio: skipping existing file='%s'", out.name)
        else:
            ffmpeg_tools.extract_segment(song, out, start, end)
            actual = ffmpeg_tools.probe_duration(out)
            if abs(actual - (end - start)) > DRIFT_WARN_SECONDS:
                log.warning(
                    "Audio: file='%s' stream-copy drift actual=%.1fs requested=%.1fs",
                    out.name,
                    actual,
                    end - start,
                )
            log.info("Audio: extracted file='%s' duration=%.1fs", out.name, actual)
            extracted += 1
        if video_src is None:
            continue
        video_out = out.with_suffix(".mp4")
        if video_out.is_file():
            log.info("Audio: skipping existing file='%s'", video_out.name)
            continue
        ffmpeg_tools.extract_video_segment(video_src, video_out, start, end)
        log.info("Audio: extracted video file='%s'", video_out.name)
        extracted += 1
    return extracted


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
        return analyze(Path(args.project_root), args.account, config.validate_season(args.season), args.force)
    except (ConfigError, ffmpeg_tools.FfmpegError, llm_tools.LlmError) as exc:
        log.error("Audio: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
