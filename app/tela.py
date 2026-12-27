"""Local video render backend (docs/PLAN-10.md): drives the `tela` binary.

Season configs with `video_backend: "local"` render each episode by executing
`tela render` on this machine instead of submitting the client submodule's
provider API (the "online" default, app/video.py). This module owns everything
tela-specific: the availability check, the frame-count formula, the fixed
pipeline flags, the command assembly, and the render execution. The UI-editable
knobs (models dir, checkpoint, lora, size, steps, spark, upscaler, extra args)
live in the season config as `tela_*` fields.
"""

from __future__ import annotations

import math
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.logger import log

# manifest provider/model identity for local renders
TELA_PROVIDER = "tela"
# tela renders at 24 fps; a render carries 17*n + 5 frames, so the smallest n
# that covers the target duration wins (5 s -> n=7 -> 124 frames ~= 5.17 s)
TELA_FPS = 24
FRAMES_STRIDE = 17
FRAMES_OFFSET = 5
# --spark / --preview take explicit on/off values
_ON = "on"
_OFF = "off"
# the UI upscaler toggle maps to this fixed spec when enabled
UPSCALER_SPEC = "relayvsr:x2:detail=0.5:interval=12"
# fixed pipeline flags, not configurable via the UI
FIXED_ARGS: tuple[tuple[str, ...], ...] = (
    ("--text-encoder", "qwen3vl_32b_minimax_h3_int8_convrot.safetensors"),
    ("--image-vae", "minimax_h3_sol_vae_int8_convrot.safetensors"),
    ("--audio-vae", "minimax_h3_audio_vae_fp32.safetensors"),
    ("--preview", _OFF),
    ("--quant", "dit=int8"),
    ("--quant", "text=int8"),
    ("--quant", "attn=int8"),
    ("--audio", "generate"),
    ("--spectral", _OFF),
    ("--cuda-graph", _OFF),
    ("--encode-cache", _ON),
    ("--strict-fastpath", _ON),
    ("--ref-cache", "auto"),
    ("--sampler", "er_sde"),
    ("--video-codec", "h264_nvenc"),
    ("--video-preset", "p4"),
    ("--crf", "15"),
    ("--pix-fmt", "yuv420p"),
    ("--seed", "-1"),
)


class TelaError(Exception):
    """Raised when a `tela render` invocation fails."""


def is_installed() -> bool:
    """True when the `tela` binary resolves on PATH."""
    return shutil.which("tela") is not None


def warn_if_missing(cfg: Any | None = None) -> None:
    """Warn when local mode is selected but a render would fail anyway."""
    if not is_installed():
        log.warning(
            "video backend is 'local' but no `tela` binary is on PATH; renders will fail until tela is installed"
        )
    models_dir = str(getattr(cfg, "tela_models_dir", "") or "")
    if models_dir and not Path(models_dir).is_dir():
        log.warning('tela models dir missing dir="%s"; renders will fail until the models are there', models_dir)


def calc_frames(duration_seconds: float) -> int:
    """Frame count for a target duration: 17*n + 5 frames at 24 fps.

    Returns the smallest 17*n + 5 that covers 24 * duration_seconds (n >= 1),
    matching the docs' num_frames formula: a 5 s target needs 120 frames, so
    n=6 (107) is too short and n=7 (124) wins.
    """
    required = TELA_FPS * duration_seconds
    n = max(1, math.ceil((required - FRAMES_OFFSET) / FRAMES_STRIDE))
    return FRAMES_STRIDE * n + FRAMES_OFFSET


def preview_size(width: int, height: int) -> tuple[int, int]:
    """Halved WxH for --preview runs, rounded down to even, each >= 64."""
    return (max(64, (width // 2) & ~1), max(64, (height // 2) & ~1))


def extra_args(text: str) -> list[str]:
    """Parse the free-form extra-args field into argv tokens."""
    return shlex.split(text or "")


def build_render_command(
    cfg: Any,
    prompt_file: Path,
    char_image: Path,
    output: Path,
    duration_seconds: float,
    preview: bool = False,
) -> list[str]:
    """Assemble the full `tela render ...` argv for one episode.

    Sections: UI-editable season-config knobs, the fixed pipeline flags, the
    calculated values (frames from the episode duration, @-prefixed prompt,
    reference image, output path), then the user's extra args verbatim.
    """
    width, height = preview_size(cfg.tela_width, cfg.tela_height) if preview else (cfg.tela_width, cfg.tela_height)
    cmd = [
        "tela",
        "render",
        "--models",
        str(cfg.tela_models_dir),
        "--checkpoint",
        str(cfg.tela_checkpoint),
        "--lora",
        str(cfg.tela_lora),
        "--spark",
        _ON if cfg.tela_spark else _OFF,
        "--steps",
        str(cfg.tela_steps),
    ]
    if cfg.tela_upscaler:
        cmd += ["--upscaler", UPSCALER_SPEC]
    cmd += ["--size", f"{width}x{height}"]
    for flag, value in FIXED_ARGS:
        cmd += [flag, value]
    cmd += ["--frames", str(calc_frames(duration_seconds))]
    cmd += ["--ref", str(char_image)]
    cmd += ["--prompt", f"@{prompt_file}"]
    cmd += ["-o", str(output)]
    cmd += extra_args(getattr(cfg, "tela_extra_args", ""))
    return cmd


def command_text(cmd: list[str]) -> str:
    """Shell-quote an assembled command for logs and the request sidecar."""
    return " ".join(shlex.quote(part) for part in cmd)


# one GPU per machine: workers=1 only serializes a single season's run, so
# renders from CONCURRENT runs (another season's direct run, or the queue
# draining alongside a direct run) share this process-wide lock
_RENDER_LOCK = threading.Lock()


def render(cmd: list[str], episode: str) -> None:
    """Run one assembled `tela render` command to completion.

    Raises TelaError with the stderr tail when the process exits non-zero; a
    zero exit with no output file is the caller's problem to detect.
    """
    log.info("%s: %s", episode, command_text(cmd))
    with _RENDER_LOCK:  # never two tela renders on the one GPU at once
        proc = subprocess.run(  # argv is assembled, never a shell string
            cmd,
            capture_output=True,
            text=True,
            check=False,
        )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()
        # keep the failure message readable: tela tracebacks run long
        tail = tail[-2000:]
        msg = f"tela render failed (exit {proc.returncode}): {tail}"
        raise TelaError(msg)


@dataclass
class RenderRecord:
    """What the wire-request sidecar stores for a local render."""

    provider: str = TELA_PROVIDER
    command: str = ""
    argv: list[str] | None = None
