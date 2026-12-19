"""Typed ffmpeg/ffprobe subprocess wrapper (docs/PLAN-1.md phase D).

All subprocess work goes through here so workflows stay small and all logging
uses app.logger. Raises FfmpegError instead of asserting.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from app.logger import log


class FfmpegError(Exception):
    """Raised when an ffmpeg/ffprobe invocation is missing or fails."""


def ensure_available() -> str:
    """Fail clearly when ffmpeg (and ffprobe) are not on PATH."""
    for tool in ("ffmpeg", "ffprobe"):
        exe = shutil.which(tool)
        if exe is None:
            msg = f"{tool} not found on PATH; install ffmpeg to run this workflow"
            raise FfmpegError(msg)
    log.debug("ffmpeg located: %s", shutil.which("ffmpeg"))
    return str(shutil.which("ffmpeg"))


def run_full(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a command, streaming stderr into the log; return the full process."""
    log.debug("run: %s", " ".join(args))
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    if proc.stderr:
        for line in proc.stderr.strip().splitlines():
            log.debug("ffmpeg: %s", line)
    if proc.returncode != 0:
        msg = f"command failed ({proc.returncode}): {' '.join(args)}\n{proc.stderr[-2000:]}"
        raise FfmpegError(msg)
    return proc


def run(args: list[str]) -> str:
    """Run a command and return its stdout as text."""
    return run_full(args).stdout


def probe_duration(path: Path) -> float:
    """Return media duration in seconds via ffprobe."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ]
    )
    try:
        data = json.loads(out)
        return float(data["format"]["duration"])
    except (KeyError, ValueError) as exc:
        msg = f"could not read duration of {path}: {exc}"
        raise FfmpegError(msg) from exc


def spectrogram(src: Path, out: Path) -> Path:
    """Full-track spectrogram: showspectrumpic 1536x512 magma log legend."""
    ensure_available()
    run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-lavfi",
            "showspectrumpic=s=1536x512:mode=combined:color=magma:scale=log:legend=1",
            str(out),
        ]
    )
    return out


_LBRACE_RE = re.compile(r"\{")


def extract_json_block(text: str) -> str:
    """Extract the last balanced {...} JSON object from ffmpeg text output."""
    start = -1
    for match in _LBRACE_RE.finditer(text):
        start = match.start()
    if start < 0:
        return ""
    depth = 0
    for pos in range(start, len(text)):
        ch = text[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : pos + 1]
    return text[start:]


def loudnorm(src: Path) -> dict[str, Any]:
    """Loudness telemetry: loudnorm two-pass measurement, parsed as JSON."""
    ensure_available()
    proc = run_full(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(src),
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ]
    )
    # loudnorm prints its measurement JSON through av_log (stderr)
    block = extract_json_block(proc.stdout + "\n" + proc.stderr)
    if not block:
        msg = f"loudnorm produced no JSON measurement for {src}"
        raise FfmpegError(msg)
    try:
        data: dict[str, Any] = json.loads(block)
    except json.JSONDecodeError as exc:
        msg = f"loudnorm JSON parse failed for {src}: {exc}"
        raise FfmpegError(msg) from exc
    return data


_EBUR128_M_RE = re.compile(r"M:(-?\d+(?:\.\d+)?)")


def ebur128(src: Path) -> str:
    """EBU R128 momentary-loudness dump parsed from the filter's log output."""
    ensure_available()
    proc = run_full(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(src),
            "-af",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ]
    )
    return extract_metadata(proc.stderr)


def extract_metadata(text: str) -> str:
    """Keep only ebur128 M/S/I/LRA summary lines from ffmpeg stderr."""
    lines = [
        ln.strip()
        for ln in text.splitlines()
        if "TARGET:" in ln and ("M:" in ln or "Summary" in ln)
    ]
    values = _EBUR128_M_RE.findall(text)
    if values:
        lines.append(f"momentary_lufs min={min(map(float, values))} max={max(map(float, values))}")
    return "\n".join(lines) + ("\n" if lines else "")


def extract_segment(src: Path, out: Path, start: float, end: float) -> Path:
    """Stream-copy cut of [start, end] seconds from src into out."""
    ensure_available()
    run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-ss",
            f"{start:.3f}",
            "-to",
            f"{end:.3f}",
            "-c",
            "copy",
            str(out),
        ]
    )
    return out


def av1_encoder() -> str:
    """Best available AV1 encoder: av1_nvenc when present, else libsvtav1.

    Probed once per process; raises FfmpegError when neither exists.
    """
    global _AV1_ENCODER
    if _AV1_ENCODER:
        return _AV1_ENCODER
    ensure_available()
    encoders = run(["ffmpeg", "-hide_banner", "-encoders"])
    for candidate in ("av1_nvenc", "libsvtav1"):
        if re.search(rf"^ V[^ ]* {candidate}", encoders, re.MULTILINE):
            _AV1_ENCODER = candidate
            log.info("av1 encoder: %s", candidate)
            return candidate
    msg = "no AV1 encoder found (neither av1_nvenc nor libsvtav1)"
    raise FfmpegError(msg)


def mux_audio(video: Path, audio: Path, out: Path) -> Path:
    """Workflow 7b: provider video + original song segment audio -> out.

    Video stream is copied; audio encoded aac; -shortest guards against
    segment drift.
    """
    ensure_available()
    run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(video),
            "-i",
            str(audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-shortest",
            str(out),
        ]
    )
    return out


_AV1_ENCODER = ""


def compress_args(src: Path, out: Path, encoder: str) -> list[str]:
    """AV1 re-encode command (TASK.md 7c defaults; audio stream copied)."""
    if encoder == "av1_nvenc":
        codec = [
            "-c:v",
            "av1_nvenc",
            "-preset",
            "p7",
            "-tune",
            "hq",
            "-multipass",
            "fullres",
            "-rc",
            "vbr",
            "-cq",
            "35",
            "-b:v",
            "0",
            "-pix_fmt",
            "p010le",
            "-spatial-aq",
            "1",
            "-temporal-aq",
            "1",
            "-aq-strength",
            "10",
            "-rc-lookahead",
            "32",
        ]
    elif encoder == "libsvtav1":
        codec = ["-c:v", "libsvtav1", "-preset", "6", "-crf", "32", "-pix_fmt", "yuv420p10le"]
    else:
        msg = f"unsupported AV1 encoder {encoder!r}"
        raise FfmpegError(msg)
    return ["ffmpeg", "-y", "-i", str(src), *codec, "-c:a", "copy", str(out)]


def compress_av1(src: Path, out: Path, encoder: str = "") -> Path:
    """Workflow 7c: re-encode to AV1 (defaults from TASK.md 7c)."""
    ensure_available()
    run(compress_args(src, out, encoder or av1_encoder()))
    return out
