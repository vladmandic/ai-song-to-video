"""Typed ffmpeg/ffprobe subprocess wrapper (docs/PLAN-1.md phase D).

All subprocess work goes through here so workflows stay small and all logging
uses app.logger. Raises FfmpegError instead of asserting.
"""

from __future__ import annotations

import codecs
import contextlib
import json
import re
import shutil
import subprocess
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import timing
from app.config import (
    DEFAULT_CODEC_HW,
    DEFAULT_CODEC_NAME,
    DEFAULT_CODEC_QUALITY,
    CodecConfig,
)
from app.logger import log


class FfmpegError(Exception):
    """Raised when an ffmpeg/ffprobe invocation is missing or fails."""


# common flags: quiet banner + stats, no interactive stdin, errors only
BASE_FLAGS = ["-hide_banner", "-nostdin", "-nostats", "-loglevel", "error"]

# quieting flags dropped from the logged command line (they only silence the
# child, they are not interesting to a reader); -loglevel/-v are stripped with
# their value (measurement runs use -loglevel info; ffprobe uses -v error)
_QUIET_FLAG_RE = re.compile(
    r"(?:^|\s)"
    r"(?:-hide_banner|-nostdin|-nostats|-y"
    r"|-loglevel(?:\s+\S+)?|-v(?:erbose)?(?:\s+\S+)?)"
    r"(?=\s|$)"
)


def _log_cmd(args: list[str]) -> str:
    """Command line for the log: the quieting flags removed, quoted."""
    line = " ".join(args)
    line = _QUIET_FLAG_RE.sub(" ", line)
    return " ".join(line.split())


def _resolve_args(args: list[str]) -> list[str]:
    """Rewrite leading 'ffmpeg'/'ffprobe' entries to the resolved binaries.

    Callers keep passing plain tool names; the manual override (or the cached
    PATH lookup) is substituted here so every invocation uses the same binary
    resolution. Args that are not exactly a tool name pass through unchanged.
    """
    out = list(args)
    if out and out[0] == "ffmpeg":
        out[0] = _ffmpeg()
    elif out and out[0] == "ffprobe":
        out[0] = _ffprobe()
    return out


_FFMPEG_PATH: str | None = None
_FFPROBE_PATH: str | None = None
# manual override (project config ffmpeg_path / SOCIALS_FFMPEG_PATH); empty =
# resolve ffmpeg + ffprobe from PATH via shutil.which
_TOOL_OVERRIDE: str = ""


def set_tool_path(path: str) -> None:
    """Set the manual ffmpeg/ffprobe path override; "" restores PATH lookup.

    Clears the resolved-tool caches so the next invocation re-resolves.
    """
    global _FFMPEG_PATH, _FFPROBE_PATH, _TOOL_OVERRIDE  # pylint: disable=global-statement
    if path == _TOOL_OVERRIDE:
        return
    _TOOL_OVERRIDE = path.strip()
    _FFMPEG_PATH = None
    _FFPROBE_PATH = None
    _ENCODER_CACHE.clear()  # the new binary may carry different encoders
    log.info("FFmpeg: override='%s'", _TOOL_OVERRIDE or "(none, PATH lookup)")


def reset_tool_cache() -> None:
    """Drop the resolved binary caches; re-reads the override + PATH lazily."""
    global _FFMPEG_PATH, _FFPROBE_PATH  # pylint: disable=global-statement
    _FFMPEG_PATH = None
    _FFPROBE_PATH = None
    _ENCODER_CACHE.clear()


def _version_line(exe: str) -> str:
    """First line of `exe -version`, best effort (never raises)."""
    try:
        proc = subprocess.run([exe, "-version"], capture_output=True, text=True, errors="replace", timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = (proc.stdout or "").strip().splitlines()
    return lines[0].strip() if lines else ""


def _ffmpeg() -> str:
    """Absolute ffmpeg path: override when set, else the PATH-resolved one."""
    global _FFMPEG_PATH
    if _FFMPEG_PATH is not None:
        return _FFMPEG_PATH
    if _TOOL_OVERRIDE:
        exe = shutil.which("ffmpeg", path=str(Path(_TOOL_OVERRIDE).parent))
        found = exe or _TOOL_OVERRIDE
    else:
        exe = shutil.which("ffmpeg")
        found = exe or ""
        if exe is None:
            raise FfmpegError("ffmpeg not found on PATH; install ffmpeg or set settings ffmpeg path")
    if not Path(found).is_file():
        raise FfmpegError(f"ffmpeg binary not found: {found}")
    _FFMPEG_PATH = found
    banner = _version_line(found)
    log.info("FFmpeg: located path='%s'%s", _FFMPEG_PATH, f" version='{banner}'" if banner else "")
    return _FFMPEG_PATH


def _ffprobe() -> str:
    """Absolute ffprobe path: override directory when set, else PATH lookup."""
    global _FFPROBE_PATH
    if _FFPROBE_PATH is not None:
        return _FFPROBE_PATH
    exe: str | None
    if _TOOL_OVERRIDE:
        exe = shutil.which("ffprobe", path=str(Path(_TOOL_OVERRIDE).parent))
        if exe is None:
            raise FfmpegError(f"ffprobe binary not found next to {_TOOL_OVERRIDE!r}")
    else:
        exe = shutil.which("ffprobe")
        if exe is None:
            raise FfmpegError("ffprobe not found on PATH; install ffmpeg or set settings ffmpeg path")
    _FFPROBE_PATH = exe
    return _FFPROBE_PATH


def ensure_available() -> str:
    """Fail clearly when ffmpeg (and ffprobe) cannot be located; cached."""
    ensure_ffprobe()  # both must resolve
    return _ffmpeg()


def ensure_ffprobe() -> str:
    """Fail clearly when ffprobe cannot be located; cached."""
    return _ffprobe()


def run_full(
    args: list[str],
    summary: str | None = None,
    drop_stderr_filter: re.Pattern[str] | None = None,
    keep_stderr_filter: Callable[[str], bool] | None = None,
    quiet: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a command; log ONE summary line on success, full as-is on failure.

    On success only *summary* (a one-line caller-provided description) is
    logged - stderr/stdout stay out of the log entirely. On failure the full
    stderr is logged verbatim via log.error so the problem is obvious. The
    filters only ever trim what is *returned/raised*; they never suppress the
    error output. *quiet* additionally suppresses the failure log (for
    callers that turn an exception into a benign empty result - they raise
    FfmpegError as usual). The full process (with complete stderr) is returned.
    """
    started = time.monotonic()
    try:
        # errors="replace": ffmpeg stderr can carry non-UTF-8 bytes (embedded
        # metadata / filenames); without it, decoding crashes with
        # UnicodeDecodeError instead of surfacing a clean FfmpegError path
        proc = subprocess.run(_resolve_args(args), capture_output=True, text=True, errors="replace", check=False)
    finally:
        timing.mark("ffmpeg", time.monotonic() - started)
    _ = drop_stderr_filter, keep_stderr_filter  # kept for parse-side callers
    if proc.returncode != 0:
        if proc.stderr and not quiet:
            log.error(
                "FFmpeg: command failed cmd='%s'\n%s",
                _log_cmd(args),
                proc.stderr.strip(),
            )
        msg = f"command failed ({proc.returncode}): {_log_cmd(args)}"
        raise FfmpegError(msg)
    # no-summary callers emit a single result line themselves after parsing;
    # only the command fallback would double-log here
    if summary:
        log.info("FFmpeg: %s", summary)
    return proc


def run(args: list[str], summary: str | None = None, quiet: bool = False) -> str:
    """Run a command and return its stdout as text."""
    return run_full(args, summary=summary, quiet=quiet).stdout


_CROPDETECT_RE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")


def detect_crop(src: Path, filterchain: str, fallback: str, limit: int = 24) -> str:
    """Run ffmpeg with a cropdetect-enabled filterchain; return "<w>:<h>:<x>:<y>".

    Executes `filterchain,loop=2,cropdetect,format=rgb24` against *src* and
    parses the last `crop=` region ffmpeg logs at info level as a
    "<w>:<h>:<x>:<y>" string. cropdetect needs >=2 frames to converge and
    logs nothing below 2, so the single frame of a still image source (e.g.
    showwavespic) is looped twice first. *limit* is the cropdetect
    per-pixel deviation threshold (default 24); faint traces need a lower one
    or their quiet edges get cropped away. *fallback* is returned when nothing
    was detected instead of failing.
    """
    args = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-nostats",
        "-loglevel",
        "info",
        "-i",
        str(src),
        "-lavfi",
        f"{filterchain},loop=loop=2:size=1:start=0,cropdetect=limit={limit}:round=2:reset=0,format=rgb24",
        "-f",
        "null",
        "-",
    ]
    proc = run_full(args, summary=f"cropdetect pass on {src.name}")
    matches = _CROPDETECT_RE.findall(proc.stderr)
    if not matches:
        log.warning("FFmpeg: cropdetect found no region for='%s'; using fallback", src.name)
        return fallback
    w, h, x, y = matches[-1]
    return f"{w}:{h}:{x}:{y}"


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
        ],
    )
    try:
        data = json.loads(out)
        duration = float(data["format"]["duration"])
    except (KeyError, ValueError) as exc:
        msg = f"could not read duration of {path}: {exc}"
        raise FfmpegError(msg) from exc
    log.info("FFmpeg: probe duration file='%s' duration=%.3fs", path.name, duration)
    return duration


def probe_video_codec(path: Path) -> str:
    """Return the video stream codec name via ffprobe ("" when unreadable)."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "json",
            str(path),
        ],
    )
    try:
        codec = str(json.loads(out)["streams"][0]["codec_name"])
    except (KeyError, IndexError, ValueError, TypeError):
        log.info("FFmpeg: probe codec file='%s' video=none", path.name)
        return ""
    log.info("FFmpeg: probe codec file='%s' codec='%s'", path.name, codec)
    return codec


def probe_frame_rate(path: Path) -> float:
    """Return the dominant video stream frame rate as a float via ffprobe (0 when none)."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate",
            "-of",
            "json",
            str(path),
        ],
    )
    try:
        numerator, _, denominator = json.loads(out)["streams"][0]["r_frame_rate"].partition("/")
        rate = float(numerator) / float(denominator or 1)
    except (KeyError, IndexError, ValueError, ZeroDivisionError):
        log.info("FFmpeg: probe frame rate file='%s' fps=none", path.name)
        return 0.0
    if rate <= 0:
        rate = 0.0
    log.info("FFmpeg: probe frame rate file='%s' fps=%.3f", path.name, rate)
    return rate


def probe_sample_rate(path: Path) -> int:
    """Return the audio sample rate in Hz via ffprobe (0 when unreadable)."""
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate",
            "-of",
            "json",
            str(path),
        ],
    )
    try:
        rate = int(json.loads(out)["streams"][0]["sample_rate"])
    except (KeyError, IndexError, ValueError):
        log.info("FFmpeg: probe sample rate file='%s' rate=none", path.name)
        return 0
    log.info("FFmpeg: probe sample rate file='%s' rate=%dHz", path.name, rate)
    return rate


def probe_info(path: Path) -> dict[str, Any]:
    """Basic technical facts about a media file via ffprobe.

    Format plus first-audio-stream basics: container/codec, duration, sizes,
    bitrates, sample rate, channels, layout and bit depth. Keys are omitted
    when the file does not carry them; raises FfmpegError when unreadable.
    """
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name,sample_rate,channels,channel_layout,bits_per_raw_sample",
            "-show_entries",
            "format=format_name,duration,size,bit_rate",
            "-of",
            "json",
            str(path),
        ],
    )
    try:
        data = json.loads(out)
        fmt = data["format"]
        stream = data["streams"][0]
    except (KeyError, IndexError, ValueError) as exc:
        msg = f"could not read file info for {path}: {exc}"
        raise FfmpegError(msg) from exc
    stream_keys = (
        "codec_name",
        "sample_rate",
        "channels",
        "channel_layout",
        "bits_per_raw_sample",
    )
    format_keys = ("format_name", "duration", "size")
    info: dict[str, Any] = {}
    for key in stream_keys + format_keys:
        value = stream.get(key) if key in stream_keys else fmt.get(key)
        if value is not None:
            info[key] = value
    # stream bitrate is often absent (vbr or container-reported); the format
    # aggregate is the meaningful number
    bitrate = stream.get("bit_rate") or fmt.get("bit_rate")
    if bitrate is not None:
        info["bit_rate"] = bitrate
    log.info(
        "FFmpeg: probe info file='%s' codec='%s' duration=%s sample_rate=%sHz",
        path.name,
        info.get("codec_name", "?"),
        info.get("duration", "?"),
        info.get("sample_rate", "?"),
    )
    return info


def probe_video_info(path: Path) -> dict[str, Any]:
    """Basic technical facts about a video file via ffprobe.

    Format-level facts (container, duration, size, bitrate) plus the first
    video and audio streams. Keys are omitted when the file does not carry
    them; raises FfmpegError when unreadable.
    """
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=index,codec_type,codec_name,width,height,r_frame_rate,nb_frames,sample_rate,channels",
            "-show_entries",
            "format=format_name,duration,size,bit_rate",
            "-of",
            "json",
            str(path),
        ],
    )
    try:
        data = json.loads(out)
        fmt = data["format"]
        streams = data.get("streams", [])
    except (KeyError, ValueError) as exc:
        msg = f"could not read video info for {path}: {exc}"
        raise FfmpegError(msg) from exc
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    info: dict[str, Any] = {key: fmt[key] for key in ("format_name", "duration", "size", "bit_rate") if fmt.get(key) is not None}
    for key in ("codec_name", "width", "height", "r_frame_rate", "nb_frames"):
        if video.get(key) is not None:
            info[f"video_{key}"] = video[key]
    # r_frame_rate like "24000/1001" -> usable float fps
    rate = str(video.get("r_frame_rate", ""))
    numerator, _, denominator = rate.partition("/")
    try:
        fps = float(numerator) / float(denominator or 1)
        if fps > 0:
            info["video_fps"] = round(fps, 3)
    except ValueError:
        pass
    for key in ("codec_name", "sample_rate", "channels"):
        if audio.get(key) is not None:
            info[f"audio_{key}"] = audio[key]
    log.info(
        "FFmpeg: probe info file='%s' video codec='%s' width=%s height=%s fps=%s duration=%s size=%s frames=%s",
        path.name,
        info.get("video_codec_name", "?"),
        info.get("video_width", "?"),
        info.get("video_height", "?"),
        info.get("video_fps", "?"),
        info.get("duration", "?"),
        info.get("size", "?"),
        info.get("video_nb_frames", "?"),
    )
    return info


def extract_artwork(path: Path, dst: Path) -> bool:
    """Copy the first embedded cover image to dst; True when one exists.

    mp3/m4a/flac carry cover art as an attached_picture stream (stream_type
    video with an mjpeg/png/webp codec or an attached_pic disposition); probe
    for that stream first, then map and stream-copy it when its codec can
    live in the target extension - never transcodes. Missing artwork is a
    normal condition (the 404 path), not a logged ffmpeg error, so probe
    before running ffmpeg at all.
    """
    dst = dst.with_suffix(".jpg")
    if dst.is_file():
        return dst.stat().st_size > 0
    probe = _has_cover_stream(path)
    if probe is not True:
        if probe is False:
            log.info("FFmpeg: no embedded artwork in file='%s'", path.name)
        return False
    try:
        run(
            [
                "ffmpeg",
                *BASE_FLAGS,
                "-y",
                "-i",
                str(path),
                "-map",
                "0:v:0",  # the attached cover image; probe confirmed it exists
                "-c",
                "copy",
                "-update",
                "1",
                str(dst),
            ],
            summary=f'extract artwork audio="{path.name}"',
            quiet=True,  # copy failure stays a silent False return
        )
    except FfmpegError:
        # a cover codec the .jpg muxer rejects (png/webp with -c copy) fails
        # here as usual; artwork is optional, so degrade instead of raising
        log.info("FFmpeg: artwork copy failed codec not muxable into jpg file='%s'", path.name)
        return False
    return dst.is_file() and dst.stat().st_size > 0


def _has_cover_stream(path: Path) -> bool | None:
    """Whether *path* carries an attached cover-image video stream.

    None when ffprobe itself fails (inconclusive); True only when a video
    stream exists - for attached-picture streams that's the cover art.
    """
    out = _probe_json(["-select_streams", "v", "-show_entries", "stream=codec_type"], path)
    if out is None:
        return None
    streams = out.get("streams")
    return isinstance(streams, list) and any(isinstance(s, dict) and s.get("codec_type") == "video" for s in streams)


def _probe_json(extra_args: list[str], path: Path) -> dict[str, Any] | None:
    """Run ffprobe with extra args and parse JSON; None when it fails."""
    args = ["ffprobe", "-v", "error", *extra_args, "-of", "json", str(path)]
    try:
        out = run(args, quiet=True)
    except FfmpegError:
        return None
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def probe_tags(path: Path) -> dict[str, str]:
    """Container-level metadata tags (title/artist/album/...) of a media file.

    Tags whose value is not human-readable (binary id3v2 priv blocks, control
    characters) are dropped. Returns {} when the file carries none or probe
    fails - never raises, so callers can treat it as optional LLM input.
    """
    out = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format_tags",
            "-of",
            "json",
            str(path),
        ],
        summary=f'probe tags audio="{path.name}"',
    )
    try:
        tags = json.loads(out)["format"].get("tags") or {}
    except (KeyError, ValueError):
        return {}
    result: dict[str, str] = {}
    for key, value in tags.items():
        text = _readable_tag(str(value))
        if text is not None:
            result[key.lower()] = text
    return result


def _readable_tag(value: Any) -> str | None:
    """Decode + validate a tag value; None when it is not readable text.

    Raw id3v2 bytes reach here as literal \\xNN escapes (this ffprobe build
    does not JSON-escape them) or as invalid-UTF-8 tails (U+FFFD); opaque
    binary payloads (Zune/Windows media GUIDs) stay undecodable. UTF-16 text
    (NUL-interleaved) is recovered to real text when it comes out mostly
    printable; everything else that is not mostly printable text is dropped.
    """
    text = str(value)
    if "\\x" in text:
        with contextlib.suppress(UnicodeDecodeError, ValueError):
            text = codecs.decode(text, "unicode_escape")
    if "\x00" in text:
        # real NUL bytes: UTF-16 text mis-decoded by ffprobe; only keep the
        # recovery when it yields mostly ASCII-printable text (opaque GUID
        # payloads decode to exotic CJK/symbol garbage and stay dropped)
        recovered = _utf16_to_text(text)
        if recovered and _mostly_ascii_printable(recovered):
            return recovered
    return text if _mostly_printable(text) else None


def _utf16_to_text(text: str) -> str:
    """Decode an ffprobe-mangled UTF-16 tag value back to plain text.

    Each surviving char maps back to one byte (the mangling only re-encodes
    bytes >= 0x80 as 2-char pairs, which the pair-merge below inverts), then
    the byte sequence is decoded as UTF-16LE. '' when it does not parse.
    """
    recovered = bytearray()
    chars = list(text)
    i = 0
    while i < len(chars):
        code = ord(chars[i])
        # lead byte >= 0xC0: next char is its 10xxxxxx continuation half
        if code >= 0xC0 and i + 1 < len(chars) and 0x80 <= ord(chars[i + 1]) <= 0xBF:
            recovered.append((((code & 0x1F) << 6) | (ord(chars[i + 1]) & 0x3F)) & 0xFF)
            i += 2
        else:
            recovered.append(code & 0xFF)
            i += 1
    try:
        return recovered.decode("utf-16-le", errors="ignore")
    except ValueError:  # UnicodeDecodeError is a subclass; errors= already ignores
        return ""


def _mostly_printable(text: str) -> bool:
    """True when the text holds no U+FFFD and few control characters."""
    if not text or "\ufffd" in text:
        return False
    control = sum(1 for ch in text if unicodedata.category(ch) in ("Cc", "Cf") and ch not in "\t\n\r")
    return control / len(text) <= 0.02


def _mostly_ascii_printable(text: str) -> bool:
    """True when the text is mostly printable ASCII (recovered UTF-16 text).

    ID3 UTF-16 tags are ASCII-written; an opaque binary GUID decoded as UTF-16
    lands in exotic CJK/symbol blocks and fails this check.
    """
    if not text:
        return False
    printable = sum(1 for ch in text if ch.isprintable() and ord(ch) < 0x80)
    return printable / len(text) >= 0.9


_SONG_SAMPLE_RATE = 44100


def normalize_song(src: Path, dst: Path) -> Path:
    """Convert src to 44.1 kHz mp3; stream-copy when it already matches."""
    ensure_available()
    if src.suffix.lower() == ".mp3" and probe_sample_rate(src) == _SONG_SAMPLE_RATE:
        log.info("FFmpeg: file='%s' already 44.1 kHz mp3; copying as-is", src)
        shutil.copy2(src, dst)
        return dst
    run(
        [
            "ffmpeg",
            *BASE_FLAGS,
            "-y",
            "-i",
            str(src),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            "-ar",
            str(_SONG_SAMPLE_RATE),
            str(dst),
        ],
        summary=f'normalize song -> audio="{dst.name}" (44.1 kHz mp3)',
    )
    return dst


def normalize_image(src: Path, dst: Path) -> Path:
    """Convert src to an RGB jpeg; keep the png encoding when the destination
    asks for it (alpha-bearing images: jpeg has no alpha channel, so a
    transparent watermark flattened to yuvj420p would burn an opaque
    rectangle). The destination extension picks the encoder.
    """
    ensure_available()
    args = ["ffmpeg", *BASE_FLAGS, "-y", "-i", str(src), "-vf"]
    if dst.suffix.lower() == ".png":
        args += ["format=rgba", str(dst)]
        summary = f'normalize image -> image="{dst.name}" (png, alpha kept)'
    else:
        args += ["format=rgb24", "-pix_fmt", "yuvj420p", "-update", "1", "-q:v", "2", str(dst)]
        summary = f'normalize image -> image="{dst.name}" (rgb jpeg)'
    run(args, summary=summary)
    return dst


# showspectrumpic draws the legend (and a frequency-label strip) outside the
# requested plot area, adding a fixed padding to the output frame. Measured at
# +282 wide / +128 tall, constant across input sizes, so subtracting it makes
# the emitted PNG land on the requested dimensions.
_SPEC_LEGEND_W = 282
_SPEC_LEGEND_H = 128


def spectrogram(src: Path, out: Path, color: str = "magma", pre: str = "", size: tuple[int, int] = (3840, 1440)) -> Path:
    """Full-track spectrogram: showspectrumpic log scale with a frequency legend.

    *color* selects the colormap; *pre* is an optional leading lavfi stage
    (e.g. a pan expression to render the side channel only); *size* is the
    emitted image dimensions in pixels.
    """
    ensure_available()
    plot_w = max(size[0] - _SPEC_LEGEND_W, 64)
    plot_h = max(size[1] - _SPEC_LEGEND_H, 64)
    lavfi = f"{pre}showspectrumpic=s={plot_w}x{plot_h}:mode=combined:color={color}:scale=log:legend=1"
    args = ["ffmpeg", *BASE_FLAGS, "-y", "-i", str(src)]
    if pre:
        args += ["-filter_complex", lavfi]
    else:
        args += ["-lavfi", lavfi]
    run(
        [*args, str(out)],
        summary=f'spectrogram image -> image="{out.name}" resolution={size[0]}x{size[1]}',
    )
    return out


def waveform(src: Path, out: Path, split_channels: bool = True) -> Path:
    """Full-track waveform envelope; L/R split for dynamics readout.

    *split_channels* keeps the two-channel render (white|cyan) for stereo
    sources; mono stems (separated voices, drums, ...) pass False so the
    image is a single trace instead of a duplicated pair.
    """
    ensure_available()
    # every option must be keyed: positional tokens bind to the next unset
    # AVOption in declaration order, so a bare "white|cyan" lands on
    # split_channels (boolean) and ffmpeg 6.1 rejects it.
    extra = "split_channels=1:colors=white|cyan" if split_channels else "colors=white"
    run(
        [
            "ffmpeg",
            *BASE_FLAGS,
            "-y",
            "-i",
            str(src),
            "-lavfi",
            f"showwavespic=s=1280x320:{extra}",
            str(out),
        ],
        summary=f'waveform image -> image="{out.name}"',
    )
    return out


def aphasemeter(src: Path) -> str:
    """Stereo phase correlation telemetry, aggregated from the meter frames."""
    ensure_available()
    proc = run_full(
        [
            "ffmpeg",
            *BASE_FLAGS,
            "-nostats",
            "-i",
            str(src),
            "-af",
            "aphasemeter=video=0,ametadata=print:key=lavfi.aphasemeter.phase:file=-",
            "-f",
            "null",
            "-",
        ]
    )
    result = _aggregate_phases(proc.stdout + "\n" + proc.stderr)
    log.info("FFmpeg: phase correlation telemetry='%s'", result)
    return result


_PHASE_RE = re.compile(r"lavfi\.aphasemeter\.phase=([-\d.eE+naif]+)")
_PHASE_NUM_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


def _aggregate_phases(text: str) -> str:
    """Summarize per-frame phase correlation samples into min/max/avg."""
    values: list[float] = []
    for match in _PHASE_RE.finditer(text):
        raw = match.group(1).strip()
        if raw.endswith(("n", "na", "inf", "-inf")) or raw in ("nan", ""):
            continue
        num = _PHASE_NUM_RE.search(raw)
        if num is None:
            continue
        values.append(float(num.group(0)))
    if not values:
        return "no phase correlation samples found"
    return f"phase correlation samples={len(values)} min={min(values):.3f} max={max(values):.3f} avg={sum(values) / len(values):.3f}"


def astats_summary(src: Path) -> str:
    """Time-domain level/crest statistics summary (RMS, peak, crest factor)."""
    ensure_available()
    proc = run_full(
        [
            "ffmpeg",
            *BASE_FLAGS,
            "-nostats",
            "-i",
            str(src),
            "-af",
            "astats=metadata=1:reset=0,ametadata=print:file=-",
            "-f",
            "null",
            "-",
        ]
    )
    text = proc.stdout + "\n" + proc.stderr
    picks: dict[str, str] = {}
    for key in ("RMS_level", "Peak_level", "Crest_factor", "Flat_factor"):
        # the last Overall.* value is the whole-track aggregate; some keys
        # (Crest_factor) only exist per channel, so fall back to the last value
        matches = re.findall(rf"lavfi\.astats\.Overall\.{key}=([-\d.eEnaif]+)", text)
        if not matches:
            matches = re.findall(rf"lavfi\.astats\.\d\.{key}=([-\d.eEnaif]+)", text)
        picks[key] = matches[-1] if matches else "?"
    lines = [f"{k.lower()}: {v}" for k, v in picks.items()]
    log.info(
        "FFmpeg: astats time-domain rms=%s peak=%s crest=%s flat=%s",
        picks["RMS_level"],
        picks["Peak_level"],
        picks["Crest_factor"],
        picks["Flat_factor"],
    )
    return "\n".join(lines) + "\n"


def spectral_stats(src: Path) -> str:
    """Spectral centroid/spread/crest/flux summary (brightness + change proxy)."""
    ensure_available()
    proc = run_full(
        [
            "ffmpeg",
            *BASE_FLAGS,
            "-nostats",
            "-i",
            str(src),
            "-af",
            "aspectralstats=win_size=2048:measure=centroid+spread+crest+flux,ametadata=print:file=-",
            "-f",
            "null",
            "-",
        ]
    )
    text = proc.stdout + "\n" + proc.stderr
    # aspectralstats emits per-frame values: aggregate across frames/channels
    agg: dict[str, list[float]] = {k: [] for k in ("centroid", "spread", "crest", "flux")}
    for key, values in agg.items():
        for match in re.finditer(rf"lavfi\.aspectralstats\.\d\.{key}=([-+\d.eEnaif]+)", text):
            raw = match.group(1)
            if raw.endswith(("n", "inf")) or raw in ("nan", ""):
                continue
            values.append(float(raw))
    lines = []
    parts = []
    for key, values in agg.items():
        if values:
            lines.append(f"{key}: avg={sum(values) / len(values):.2f} max={max(values):.2f}")
            parts.append(f"{key} avg={sum(values) / len(values):.2f} max={max(values):.2f}")
        else:
            lines.append(f"{key}: n/a")
            parts.append(f"{key} n/a")
    log.info("FFmpeg: aspectralstats spectral='%s'", ", ".join(parts))
    return "\n".join(lines) + "\n"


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
            "-nostdin",
            "-nostats",
            "-i",
            str(src),
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        summary="loudness measurement",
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
    log.info("FFmpeg: loudnorm measurement=%s", data)
    return data


# the meter prints "M:" right-padded ("M: -36.9") for non-silent values and
# glued ("M:-120.7") while silent, so allow any amount of whitespace
_EBUR128_M_RE = re.compile(r"M:\s*(-?\d+(?:\.\d+)?)")
_EBUR128_SUMMARY_NUM_RE = re.compile(r"(I|LRA|LRA low|LRA high|Threshold):\s*(-?[\d.]+) LU(?:FS|S)?")


def ebur128(src: Path) -> dict[str, Any]:
    """EBU R128 loudness measurement, parsed into a dict.

    Runs the ebur128 filter, then parses both the per-frame momentary-loudness
    ticks and the final multi-line Summary report (I/LRA/thresholds) into one
    dict. Also returns the raw stderr under key "raw" for the ebur128.txt dump.
    """
    ensure_available()
    proc = run_full(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-loglevel",
            "info",
            "-i",
            str(src),
            "-af",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ],
        summary="ebur128 loudness measurement",
    )
    return extract_metadata(proc.stderr)


def extract_metadata(text: str) -> dict[str, Any]:
    """Parse ebur128 stderr into a dict: momentary-loudness stats + final I/LRA."""
    data: dict[str, Any] = {}
    momentary = [float(v) for v in _EBUR128_M_RE.findall(text)]
    if momentary:
        data["momentary_samples"] = len(momentary)
        data["momentary_min_lufs"] = round(min(momentary), 1)
        data["momentary_max_lufs"] = round(max(momentary), 1)
        data["momentary_avg_lufs"] = round(sum(momentary) / len(momentary), 1)
    # final report: take the LAST match of each key (the Summary block wins
    # over any earlier per-frame values that share the same key names)
    summary = {key: float(val) for key, val in _EBUR128_SUMMARY_NUM_RE.findall(text)}
    if "lra" in summary:  # only trust the summary once we have the final report
        data["integrated_lufs"] = summary.get("i", 0.0)
        data["lra_lufs"] = summary["lra"]
        for key in ("lra_low", "lra_high", "threshold"):
            if key in summary:
                data[f"{key}_lufs"] = summary[key]
    data["raw"] = text
    if len(data) > 1:  # more than just the empty "raw" key
        log.info(
            "FFmpeg: ebur128 %s",
            ", ".join(f"{k}={v}" for k, v in data.items() if k != "raw"),
        )
    return data


def extract_segment(src: Path, out: Path, start: float, end: float) -> Path:
    """Stream-copy cut of [start, end] seconds from src into out."""
    ensure_available()
    run(
        [
            "ffmpeg",
            *BASE_FLAGS,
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
        ],
        summary=f'extract segment audio="{out.name}" start={start:.3f} end={end:.3f}',
    )
    return out


def extract_video_segment(src: Path, out: Path, start: float, end: float) -> Path:
    """Stream-copy cut of [start, end] seconds from a video file into out."""
    ensure_available()
    run(
        [
            "ffmpeg",
            *BASE_FLAGS,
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
        ],
        summary=f'extract segment video="{out.name}" start={start:.3f} end={end:.3f}',
    )
    return out


def concat_videos(paths: list[Path], out: Path) -> Path:
    """Seamlessly concatenate episode videos into one file.

    Stream-copies when every clip shares codec/parameters (the common case:
    all renders come from the same provider settings); falls back to an
    H.264/AAC re-encode when the concat demuxer rejects mixed streams.
    """
    ensure_available()
    if not paths:
        raise ValueError("concat_videos: no paths given")
    if len(paths) < 2:
        # copy, not move: the single episode video stays in place, keeping
        # the manifest's file reference and the artifact viewer intact
        shutil.copyfile(paths[0], out)
        return out
    list_file = out.with_name(out.name + ".concat.txt")

    # concat-demuxer quoting: a single quote inside the path must be escaped as
    # '\'' or the list file stops parsing (an apostrophe in the project root
    # used to fail both the copy attempt and its re-encode fallback)
    def _quote(path: Path) -> str:
        return str(path.resolve()).replace("'", r"'\''")

    list_file.write_text("".join(f"file '{_quote(p)}'\n" for p in paths), encoding="utf-8")
    base = ["ffmpeg", *BASE_FLAGS, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file)]
    try:
        try:
            run(
                [*base, "-c", "copy", str(out)],
                summary=f"concat videos parts={len(paths)} video='{out.name}'",
            )
        except FfmpegError:
            log.info("FFmpeg: concat stream-copy failed; re-encoding")
            run(
                [*base, "-c:v", "libx264", "-crf", "20", "-c:a", "aac", str(out)],
                summary=f"concat videos parts={len(paths)} video='{out.name}' re-encoded",
            )
    finally:
        list_file.unlink(missing_ok=True)
    # the run() summaries above already logged the outcome once; no second line
    return out


# codec family -> (hardware encoder, software encoder, ffprobe codec name)
_CODECS: dict[str, tuple[str, str, str]] = {
    "av1": ("av1_nvenc", "libsvtav1", "av1"),
    "x265": ("hevc_nvenc", "libx265", "hevc"),
    "x264": ("h264_nvenc", "libx264", "h264"),
}

# output pixel format per encoder: 10-bit where the family carries it
_PIX_FMT: dict[str, str] = {
    "av1_nvenc": "p010le",
    "libsvtav1": "yuv420p10le",
    "hevc_nvenc": "p010le",
    "libx265": "yuv420p10le",
    "h264_nvenc": "yuv420p",
    "libx264": "yuv420p",
}


def pix_fmt_for(encoder: str) -> str:
    """The output pixel format an encoder of this repo renders with.

    The av1/hevc families carry 10-bit samples; encoding their intermediates
    as 8-bit would silently downgrade everything encoded downstream. The
    caller passes an encoder name from the codec tables above (or the dlss
    module's argv); unknown encoders default to 8-bit.
    """
    return _PIX_FMT.get(encoder, "yuv420p")


# the 0-10 quality slider mapped onto encoder rates; lower is better, and the
# middle step (index 5) is the pre-slider default for every encoder
_QUALITY: dict[str, list[int]] = {
    "av1_nvenc": [51, 46, 42, 39, 35, 32, 29, 25, 21, 17, 13],
    "libsvtav1": [54, 49, 44, 40, 36, 32, 28, 24, 20, 16, 12],
    "hevc_nvenc": [51, 46, 42, 39, 35, 33, 30, 27, 23, 19, 15],
    "libx265": [45, 41, 37, 34, 31, 28, 25, 22, 19, 16, 13],
    "h264_nvenc": [51, 46, 42, 39, 35, 32, 29, 26, 22, 18, 14],
    "libx264": [34, 31, 28, 26, 24, 22, 20, 18, 15, 12, 9],
}

_ENCODER_CACHE: dict[str, str] = {}


def final_codec_name(codec: str) -> str:
    """ffprobe codec name a finished file of this family carries."""
    return _CODECS[codec][2]


def encoder_for(codec: str) -> str:
    """Resolve the encoder for a codec family under the hw preference.

    Hardware first (falling back to the software encoder when NVENC is absent)
    unless hardware acceleration is off. Probed once per process per setting.
    """
    if codec not in _CODECS:
        msg = f"unsupported codec {codec!r}"
        raise FfmpegError(msg)
    hw_encoder, sw_encoder, _ = _CODECS[codec]
    candidates = (hw_encoder, sw_encoder) if _CODEC_HW else (sw_encoder,)
    cache_key = f"{codec}:{_CODEC_HW}"
    cached = _ENCODER_CACHE.get(cache_key)
    if cached:
        return cached
    ensure_available()
    listing = run(["ffmpeg", "-hide_banner", "-nostdin", "-encoders"], summary="list encoders")
    for candidate in candidates:
        if re.search(rf"^ V[^ ]* {candidate}", listing, re.MULTILINE):
            _ENCODER_CACHE[cache_key] = candidate
            log.info("FFmpeg: encoder='%s' mode='%s'", candidate, "hw" if candidate == hw_encoder else "software")
            return candidate
    msg = f"no encoder found for {codec} (tried {', '.join(candidates)})"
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
            *BASE_FLAGS,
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
        ],
        summary=(f'mux audio: video="{video.name}" segment="{audio.name}" -> video="{out.name}"'),
    )
    return out


# project codec settings (set_codecs)
_CODEC_NAME = DEFAULT_CODEC_NAME
_CODEC_HW = DEFAULT_CODEC_HW
_CODEC_QUALITY = DEFAULT_CODEC_QUALITY


def set_codecs(cfg: CodecConfig) -> None:
    """Apply the project 7c codec settings for later compress runs."""
    global _CODEC_NAME, _CODEC_HW, _CODEC_QUALITY
    cfg.validate()
    _CODEC_NAME = cfg.codec
    _CODEC_HW = cfg.hw
    _CODEC_QUALITY = cfg.quality


def compress_args(src: Path, out: Path, encoder: str, quality: int | None = None) -> list[str]:
    """7c re-encode command: encoder flags + the quality slider's rate value."""
    if encoder not in _QUALITY:
        msg = f"unsupported encoder {encoder!r}"
        raise FfmpegError(msg)
    step = _CODEC_QUALITY if quality is None else quality
    rate = str(_QUALITY[encoder][step])
    pix_fmt = _PIX_FMT[encoder]
    if encoder.endswith("_nvenc"):
        flags = [
            "-c:v",
            encoder,
            "-preset",
            "p7",
            "-tune",
            "hq",
            "-rc",
            "vbr",
            "-cq",
            rate,
            "-b:v",
            "0",
            "-pix_fmt",
            pix_fmt,
            "-spatial-aq",
            "1",
            "-temporal-aq",
            "1",
            "-aq-strength",
            "10",
            "-rc-lookahead",
            "32",
        ]
        if encoder == "av1_nvenc":
            flags += ["-multipass", "fullres"]
    elif encoder == "libsvtav1":
        flags = ["-c:v", encoder, "-preset", "6", "-crf", rate, "-pix_fmt", pix_fmt]
    elif encoder == "libx265":
        flags = ["-c:v", encoder, "-preset", "medium", "-crf", rate, "-pix_fmt", pix_fmt]
    else:  # libx264
        flags = ["-c:v", encoder, "-preset", "medium", "-crf", rate, "-pix_fmt", pix_fmt]
    return ["ffmpeg", *BASE_FLAGS, "-y", "-i", str(src), *flags, "-c:a", "copy", str(out)]


def dlss_encode() -> tuple[str, int]:
    """(encoder name, rate) for the dlss intermediate render.

    The intermediate follows the hw preference like the 7c compress: the
    nvenc encoder of the configured family when hw is on, its software
    encoder otherwise. The rate is the quality slider's value on that
    encoder's ladder; under nvenc the dlss module passes it as `cq` instead
    of the generic `crf` stream option, which nvenc ignores.
    """
    enc = _CODECS[_CODEC_NAME][0 if _CODEC_HW else 1]
    return enc, _QUALITY[enc][_CODEC_QUALITY]


def dlss_preset() -> str:
    """The encoder preset the intermediate render runs with.

    The dlss intermediate must rate-control like the delivered encode, not
    like the encoder's defaults: the hw encoders run p7 (what 7c passes),
    libsvtav1 preset 6, the x265/x264 software encoders preset medium.
    """
    enc, _ = dlss_encode()
    if enc.endswith("_nvenc"):
        return "p7"
    return {"libsvtav1": "6"}.get(enc, "medium")


def compress(src: Path, out: Path, codec: str = "") -> Path:
    """Workflow 7c: re-encode under the configured codec family."""
    ensure_available()
    enc = encoder_for(codec or _CODEC_NAME)
    run(
        compress_args(src, out, enc),
        summary=(f'compress: encoder={enc} quality={_CODEC_QUALITY}/10 video="{out.name}"'),
    )
    return out
