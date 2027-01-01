"""Local video render backend (docs/PLAN-10.md): drives the `tela` binary.

Season configs with `video_backend: "local"` render on this machine instead of
submitting the client submodule's provider API (the "online" default,
app/video.py). The local backend has two sub-modes (`tela_mode`):

- "serve" (default): one `tela serve` daemon per run carries the model and
  pipeline defaults; each episode is submitted to it over its
  OpenAI-compatible HTTP API (POST /v1/videos, polled to completion, the mp4
  downloaded) and the daemon is shut down when the run ends.
- "render": each episode runs `tela render` directly, exactly as before.

This module owns everything tela-specific: the availability check, the
frame-count formula, the fixed pipeline flags, the command/payload assembly,
and the render execution. The UI-editable knobs (models dir, checkpoint,
lora, size, steps, spark, upscaler, extra args) live in the season config as
`tela_*` fields.
"""

from __future__ import annotations

import base64
import math
import mimetypes
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app import config, progress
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
# serve-mode HTTP knobs: how long the daemon may take to come up, how often a
# running job is re-checked, and how often its progress is logged
SERVE_HOST = "127.0.0.1"
SERVE_READY_TIMEOUT = 300.0
SERVE_POLL_SECONDS = 2.0
SERVE_PROGRESS_EVERY = 30.0
SERVE_JOB_ENDPOINT = "/v1/videos"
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
    # no --strict-fastpath: tela 0.6.3 fail-closes on benign degradation
    # (heap_parks/ensure_vram + cudaHostRegister fallback) that every render
    # hits on a 24 GiB card - the DiT and the text encoder cannot stay resident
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


def is_local(cfg: Any) -> bool:
    """True when the season renders on this machine instead of a provider API.

    The single predicate every consumer (video dispatch, prompt headers) reads,
    so "local" never means two different things in two places.
    """
    return getattr(cfg, "video_backend", config.DEFAULT_VIDEO_BACKEND) == config.VIDEO_BACKEND_LOCAL


def effective_provider(cfg: Any) -> str:
    """The provider the video step will actually use for this season."""
    return TELA_PROVIDER if is_local(cfg) else str(cfg.provider)


def effective_model(cfg: Any) -> str:
    """The model the video step will actually use for this season.

    An empty tela checkpoint means "tela's built-in default", so it reports as
    `default` rather than an empty string a reader would take for missing data.
    """
    if is_local(cfg):
        return str(getattr(cfg, "tela_checkpoint", "") or "default")
    return str(cfg.provider_model)


def warn_if_missing(cfg: Any | None = None) -> None:
    """Warn when local mode is selected but a render would fail anyway."""
    if not is_installed():
        log.warning("video backend is 'local' but no `tela` binary is on PATH; renders will fail until tela is installed")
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


# the tela binary path + version banner are logged once per process, on the
# first use (render or serve start), the same way ffmpeg does when it locates
_TELA_BINARY_LOGGED = False


def log_binary_once() -> None:
    """Log the resolved `tela` path and its version banner on first use."""
    global _TELA_BINARY_LOGGED  # pylint: disable=global-statement
    if _TELA_BINARY_LOGGED:
        return
    _TELA_BINARY_LOGGED = True
    exe = shutil.which("tela")
    if exe is None:
        return
    version = ""
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, text=True, errors="replace", timeout=60, check=False)
        lines = (proc.stdout or "").strip().splitlines()
        version = lines[0].strip() if lines else ""
    except (OSError, subprocess.SubprocessError):
        pass
    log.info("tela located: %s%s", exe, f" | {version}" if version else "")


# one GPU per machine: workers=1 only serializes a single season's run, so
# renders from CONCURRENT runs (another season's direct run, or the queue
# draining alongside a direct run) share this process-wide lock
_RENDER_LOCK = threading.Lock()


def render(cmd: list[str], episode: str) -> None:
    """Run one assembled `tela render` command to completion.

    Raises TelaError with the stderr tail when the process exits non-zero; a
    zero exit with no output file is the caller's problem to detect.
    """
    log_binary_once()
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


# ---------------------------------------------------------------------------
# serve sub-mode: one `tela serve` daemon for a whole season batch
# ---------------------------------------------------------------------------


def find_free_port(host: str = SERVE_HOST) -> int:
    """Ask the OS for an unused TCP port on the host."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def build_serve_command(cfg: Any, host: str, port: int) -> list[str]:
    """Assemble the full `tela serve ...` argv: the server half of a render.

    Carries every model/pipeline default the render command would pass
    (models dir, checkpoint, lora, text/image/audio encoders, quantization,
    caches, sampler/steps, spark, upscaler, codec settings). The per-episode
    values (prompt, size, frames, seed, audio, reference image) go to the
    /v1/videos payloads instead - see :func:`build_job_payload`.
    """
    cmd = [
        "tela",
        "serve",
        "--listen",
        f"{host}:{port}",
        "--models",
        str(cfg.tela_models_dir),
        "--checkpoint",
        str(cfg.tela_checkpoint),
        "--lora",
        str(cfg.tela_lora),
        "--text-encoder",
        "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
        "--image-vae",
        "minimax_h3_sol_vae_int8_convrot.safetensors",
        "--audio-vae",
        "minimax_h3_audio_vae_fp32.safetensors",
        "--spark",
        _ON if cfg.tela_spark else _OFF,
        "--steps",
        str(cfg.tela_steps),
    ]
    if cfg.tela_upscaler:
        cmd += ["--upscaler", UPSCALER_SPEC]
    for flag, value in (
        ("--quant", "dit=int8"),
        ("--quant", "text=int8"),
        ("--quant", "attn=int8"),
        ("--spectral", _OFF),
        ("--cuda-graph", _OFF),
        ("--encode-cache", _ON),
        # --strict-fastpath intentionally absent: see FIXED_ARGS above
        ("--ref-cache", "auto"),
        ("--sampler", "er_sde"),
        ("--video-codec", "h264_nvenc"),
        ("--video-preset", "p4"),
        ("--crf", "15"),
        ("--pix-fmt", "yuv420p"),
    ):  # the pipeline defaults FIXED_ARGS carries for `tela render`
        cmd += [flag, value]
    cmd += extra_args(getattr(cfg, "tela_extra_args", ""))
    return cmd


def image_data_uri(image: Path) -> str:
    """Inline a local image as a data: URI for the job payload.

    The serve API only accepts remote URLs, data URIs or an actual upload for
    `input_reference` - local paths are rejected - so the character image
    rides inline in the JSON job.
    """
    mime = mimetypes.guess_type(image.name)[0] or "image/jpeg"
    encoded = base64.b64encode(image.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def build_job_payload(
    prompt_text: str,
    char_image: Path,
    width: int,
    height: int,
    frames: int,
) -> dict[str, Any]:
    """The per-episode POST /v1/videos body (the render half of a render).

    Field names mirror the tela render flags verified against the 0.6.1
    serve API: size WxH, frame count, random seed, generated audio, and the
    character reference as a data URI.
    """
    return {
        "prompt": prompt_text,
        "size": f"{width}x{height}",
        "frames": frames,
        "seed": -1,
        "audio": "generate",
        "input_reference": image_data_uri(char_image),
    }


@dataclass
class ServeJob:
    """One episode's prepared /v1/videos submission."""

    payload: dict[str, Any]
    output: Path
    sidecar: dict[str, Any] = field(default_factory=dict)


class ServeServer:
    """A `tela serve` session owned by one video run.

    start() boots the daemon (with --start-free the models load on the first
    request, so readiness does not wait on a load), submit/wait/download run
    one episode's job, and close() shuts the daemon down. The run drives
    episodes strictly one at a time (single GPU) through run_episode().
    """

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        self.port = find_free_port()
        self.base_url = f"http://{SERVE_HOST}:{self.port}"
        self.command = build_serve_command(cfg, SERVE_HOST, self.port)
        self._proc: subprocess.Popen[bytes] | None = None
        self._client: httpx.Client | None = None
        self._log_handle = None  # io.BytesIO-ish file handle, kept for the failure tail
        self._log_name = ""

    def start(self) -> None:
        """_binary_once()
        logBoot the daemon and wait until /health reports it ready."""
        log.info("%s", command_text(self.command))
        # the daemon outlives this statement: keep the log file open until close()
        fd, name = tempfile.mkstemp(prefix="tela-serve-", suffix=".log")
        # R1732 suppressed globally; workflow modules intentionally keep log
        # handles beyond their allocating statement (ruff needs this noqa here)
        self._log_handle = open(fd, "wb+")  # noqa: SIM115
        self._log_name = name
        self._proc = subprocess.Popen(  # argv is assembled, never a shell string
            self.command,
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
        )
        self._client = httpx.Client(base_url=self.base_url, timeout=httpx.Timeout(120.0))
        deadline = time.monotonic() + SERVE_READY_TIMEOUT
        proc = self._proc
        while True:
            if proc.poll() is not None:
                # capture BEFORE close(): close() drops the log handle (and
                # nulls self._proc), and the daemon's own output is the only
                # clue why it died
                code = proc.returncode
                tail = self._log_tail()
                self.close()
                raise TelaError(f"tela serve exited early (code {code}): {tail}")
            try:
                health = self._client.get("/health").json()
            except (httpx.HTTPError, ValueError):
                health = None
            if isinstance(health, dict) and health.get("ready"):
                log.info("tela serve ready on %s", self.base_url)
                return
            if time.monotonic() > deadline:
                tail = self._log_tail()
                self.close()
                raise TelaError(f"tela serve not ready after {SERVE_READY_TIMEOUT:.0f}s: {tail}")
            time.sleep(0.5)

    def prepare_episode(
        self,
        prompt_file: Path,
        char_image: Path,
        output: Path,
        duration_seconds: float,
        preview: bool = False,
    ) -> ServeJob:
        """Build one episode's job payload + the wire-request sidecar record."""
        width, height = preview_size(self.cfg.tela_width, self.cfg.tela_height) if preview else (self.cfg.tela_width, self.cfg.tela_height)
        payload = build_job_payload(
            prompt_file.read_text(encoding="utf-8"),
            char_image,
            width,
            height,
            calc_frames(duration_seconds),
        )
        # the sidecar records the job without megabytes of base64: the
        # reference image goes back to its path on disk
        fields = dict(payload)
        fields["input_reference"] = str(char_image)
        sidecar = {
            "endpoint": f"tela serve {SERVE_JOB_ENDPOINT}",
            "server": {"command": command_text(self.command), "url": self.base_url},
            "job": fields,
            "output": str(output),
        }
        return ServeJob(payload=payload, output=output, sidecar=sidecar)

    def run_episode(self, episode: str, job: ServeJob) -> None:
        """Submit one job, poll it to completion, save the mp4, clean up."""
        if self._client is None:
            raise TelaError("tela serve is not started")
        log.info(
            "%s: POST %s size=%s frames=%s",
            episode,
            self.base_url + SERVE_JOB_ENDPOINT,
            job.payload["size"],
            job.payload["frames"],
        )
        response = self._client.post(SERVE_JOB_ENDPOINT, json=job.payload)
        # the docs (tela docs/cli.md) spec the async enqueue as 202; accept any 2xx
        if response.status_code not in (200, 202):
            raise TelaError(f"tela serve refused the job (HTTP {response.status_code}): {response.text.strip()[-500:]}")
        body = response.json()
        job_id = str(body.get("id") or "")
        if not job_id:
            raise TelaError(f"tela serve returned no job id: {str(body)[:500]}")
        log.info("%s: job %s queued", episode, job_id)
        try:
            self._wait_for(episode, job_id)
            content = self._client.get(f"{SERVE_JOB_ENDPOINT}/{job_id}/content")
            if content.status_code != 200:
                raise TelaError(f"job {job_id} content fetch failed (HTTP {content.status_code})")
            job.output.write_bytes(content.content)
        finally:
            # the job state is server-side only; removing it keeps the daemon lean
            try:
                self._client.delete(f"{SERVE_JOB_ENDPOINT}/{job_id}")
            except httpx.HTTPError:  # cleanup is best-effort, the render already landed
                log.warning("%s: could not delete job %s from the server", episode, job_id)

    def _wait_for(self, episode: str, job_id: str) -> None:
        """Poll GET /v1/videos/{id} until the job completes or fails."""
        client = self._client
        if client is None:
            raise TelaError("tela serve is not started")
        last_report = 0.0
        while True:
            if self._proc is not None and self._proc.poll() is not None:
                raise TelaError(f"tela serve exited (code {self._proc.returncode}) while {episode} was rendering: {self._log_tail()}")
            response = client.get(f"{SERVE_JOB_ENDPOINT}/{job_id}")
            if response.status_code != 200:
                raise TelaError(f"job {job_id} status fetch failed (HTTP {response.status_code})")
            data = response.json()
            # tela is the only provider that reports progress INSIDE a job:
            # forward the 0..100 percentage to the run's progress record as an
            # intra-step fraction so the UI bar advances while the episode
            # renders (the integer step counter only moves on completion)
            pct = data.get("progress")
            if isinstance(pct, (int, float)) and not isinstance(pct, bool):
                progress.set_detail(float(pct) / 100.0, episode)
            status = str(data.get("status") or "")
            if status == "completed":
                return
            if status in ("failed", "error"):
                error = data.get("error")
                detail = error.get("message", "") if isinstance(error, dict) else str(error or "")
                raise TelaError(f"tela serve job {job_id} {status or 'failed'}: {detail.strip()[-1000:] or 'no error recorded'}")
            now = time.monotonic()
            if now - last_report >= SERVE_PROGRESS_EVERY:
                log.info("%s: job %s %s (progress %s)", episode, job_id, status or "queued", data.get("progress"))
                last_report = now
            time.sleep(SERVE_POLL_SECONDS)

    def _log_tail(self) -> str:
        """The last lines of the daemon log, for a readable failure message."""
        if self._log_handle is None:
            return ""
        try:
            self._log_handle.seek(0)
            text = self._log_handle.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""
        return text[-2000:]

    def close(self) -> None:
        """Stop the daemon. Safe to call more than once / before start()."""
        proc, self._proc = self._proc, None
        if self._client is not None:
            self._client.close()
            self._client = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        if self._log_handle is not None:
            self._log_handle.close()
            self._log_handle = None
        # the daemon log is a scratch file: every serve run used to leave one
        # behind in the temp dir (any failure message already carries its tail)
        if self._log_name:
            Path(self._log_name).unlink(missing_ok=True)
            self._log_name = ""
