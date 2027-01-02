"""Workflow 8 - REST API server (docs/PLAN-5.md phase A).

FastAPI app exposing every workflow through the same module functions the CLI
uses. Long runs execute as asyncio tasks; a RunRegistry mirrors state to
project/runs.json so restarts can report lost in-flight runs (workflows are
idempotent, so re-triggering is safe). Optional bearer auth via SOCIALS_API_KEY.
When web/dist exists it is mounted at / for single-process production serving.
Run: `python -m app.server` or `socials serve`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import mimetypes
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import zipfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any, ClassVar
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile

from app import __version__ as app_version
from app import api_models as models
from app import config, progress, timing
from app import dlss as dlss_tools
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app import video as video_tools
from app import watermark as watermark_tools
from app.config import ConfigError, season_dirs
from app.logger import log
from app.runs import RUN_LOG_DIR, RunRegistry

API_PREFIX = "/api/v1"

# upload limits (PLAN-UI phase 2): 200MB cap, streamed to disk
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
UPLOAD_CHUNK = 1024 * 1024
AUDIO_SUFFIXES = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".opus", ".webm"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
# per-run log capture (PLAN-UI phase 7): server-side tail per finished run
RUN_LOG_TAIL_BYTES = 256 * 1024
# season copy (PLAN-UI phase 7): season_dirs keys always copied alongside
# config.json (image_analysis nests inside image, so image covers both;
# audio/analysis is covered by the audio flag when it is set)
_COPY_ALWAYS_DIRS = ("prompt", "image")


def _root(request: Request) -> Path:
    return Path(request.app.state.project_root)


def _video_path(dirs: dict[str, Path], name: str) -> Path:
    """Resolve a video name: delivered files live in video/; a not-yet
    finalized provider render sits in video/raw/ under the same name."""
    path = _safe_child(dirs["video"], name)
    if path.is_file():
        return path
    raw_dir = dirs.get("raw")
    raw_path = _safe_child(raw_dir, name) if raw_dir is not None else path
    return raw_path if raw_path.is_file() else path


def _run_workflow(registry: RunRegistry, request: Request, run: models.RunStatus, body: models.RunRequest) -> None:
    """Execute one workflow run; its log output is captured per run (PLAN-UI 7).

    Runs inside asyncio.to_thread, so tagging by thread name is safe: the
    tagger only matches records logged from this exact worker thread.
    """
    root = _root(request)
    tag = f"run-{run.id}"
    # _run_workflow always executes on its dedicated to_thread worker, so
    # tagging that thread's name is enough to separate this run's log lines
    worker = threading.current_thread()
    original_name = worker.name
    worker.name = tag

    class _TagFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            return record.threadName == tag

    log_dir = registry.root / RUN_LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_dir / f"{run.id}.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    handler.addFilter(_TagFilter())
    log.addHandler(handler)
    final_status = "failed"  # the end line reports the real outcome even on exceptions
    try:
        log.info(
            "Run: start id='%s' workflow='%s' account='%s' season='%s' force=%s",
            run.id,
            body.workflow,
            run.account,
            run.season,
            body.force,
        )
        try:
            if progress.cancelled(run.id):
                # queued while the user cancelled it: never start, never submit
                registry.update(run.id, "failed", "cancelled by user")
                raise progress.Aborted(f"run {run.id} cancelled before start")
            code = _invoke(body.workflow, root, run.account, run.season, body)
            # EXIT_REUSED: every step was already done (nothing generated) -
            # still a success, recorded with a "reused" note for the UI
            reused = code == config.EXIT_REUSED
            final_status = "succeeded" if code in (0, config.EXIT_REUSED) else "failed"
            registry.update(
                run.id,
                final_status,
                "" if final_status == "succeeded" else f"exit code {code}",
                "reused" if reused else "",
            )
        # workflow errors surface through the run record
        # pylint: disable-next=broad-exception-caught
        except Exception as exc:
            log.warning("Run: stopped id='%s' error='%s'", run.id, exc)
            registry.update(run.id, final_status, str(exc))
    finally:
        # retire the live bar BEFORE the end line: its final paint belongs
        # right after the last Progress: line, not below Run: end
        progress.forget(run.id)
        log.info("Run: end id='%s' workflow='%s' status='%s'", run.id, body.workflow, final_status)
        log.removeHandler(handler)
        handler.close()
        worker.name = original_name
        # the registry records are terminal by now: forget() above dropped the progress record


def _invoke(workflow: str, root: Path, account: str, season: str, body: models.RunRequest) -> int:
    if workflow == "init":
        from app import init

        return init.re_init(root, account, season, body.force)
    if workflow == "madmom":
        from app import madmom

        return madmom.madmom(root, account, season, body.force)
    if workflow == "audio":
        from app import analyze

        return analyze.analyze(root, account, season, body.force)
    if workflow == "asr":
        from app import asr

        # device comes from the main project settings (config.json / env);
        # a per-run value can still pin it when explicitly set
        try:
            main_device = config.load_project_config(root).device
        except (ConfigError, OSError, ValueError):
            main_device = ""

        args = argparse.Namespace(
            project_root=str(root),
            account=account,
            season=season,
            genre="",
            align=body.align,
            device=body.device or main_device,
            compile=False,
            force=body.force,
        )
        return asr.run_asr(args)
    if workflow == "image":
        from app import analyze_image

        return analyze_image.analyze_image(root, account, season, body.force)
    if workflow == "guides":
        from app import guides

        return guides.guides(root, account, season, body.force)
    if workflow == "prompts":
        from app import prompts

        return prompts.prompts(
            root,
            account,
            season,
            body.force,
            dry_run=False,
            ref_audio=body.ref_audio,
            use_lyrics=body.use_lyrics,
            ref_vocals=body.ref_vocals,
            episodes=body.episodes,
        )
    if workflow == "caption":
        from app import caption

        return caption.captions(
            root,
            account,
            season,
            body.force,
            caption.normalize_tags(body.tags),
            episodes=body.episodes,
        )
    if workflow == "video":
        return video_tools.video(
            root,
            account,
            season,
            body.force,
            body.preview,
            body.episodes,
            ref_audio=body.ref_audio,
            ref_vocals=body.ref_vocals,
        )
    if workflow == "dlss":
        return dlss_tools.dlss_workflow(root, account, season, body.force, body.episodes)
    if workflow == "finalize":
        from app import finalize as finalize_mod

        return finalize_mod.finalize(root, account, season, body.force, body.episodes, body.no_compress)
    msg = f"unknown workflow {workflow!r}"
    raise ConfigError(msg)


async def _store_upload(upload: UploadFile, dst: Path) -> int:
    """Stream an UploadFile to dst with a size cap; replace atomically.

    Returns the stored size. Over-limit uploads leave no partial file behind.
    """
    # unique scratch name: two simultaneous uploads of the same field would
    # otherwise interleave their bytes into one shared ".part" file
    tmp = dst.with_name(f"{dst.name}.{uuid4().hex[:8]}.part")
    size = 0
    try:
        with tmp.open("wb") as handle:
            while chunk := await upload.read(UPLOAD_CHUNK):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    msg = f"upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)}MB limit: {upload.filename}"
                    raise HTTPException(status_code=413, detail=msg)
                handle.write(chunk)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
        await upload.close()
    return size


def _season_dirs(request: Request, account: str, season: str) -> dict[str, Path]:
    root = _root(request)
    # both identifiers reach path construction from raw URL params: validate
    # them here so a malformed name 400s instead of wandering the filesystem
    try:
        config.validate_name(account, "account")
        config.validate_season(season)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not (root / account / season / "config.json").is_file():
        msg = f"season not found: {account}/{season}"
        raise HTTPException(status_code=404, detail=msg)
    return season_dirs(root, account, season)


def _safe_child(base: Path, *parts: str) -> Path:
    """Resolve a path under base with no traversal outside it."""
    resolved = (base / Path(*parts)).resolve()
    if not resolved.is_relative_to(base.resolve()):
        msg = f"path escapes season directory: {'/'.join(parts)}"
        raise HTTPException(status_code=400, detail=msg)
    return resolved


def _open_in_file_manager(path: Path) -> None:
    """Open a directory in the desktop file manager, detached from the server.

    Windows spawns `start` (opens Explorer; `os.startfile` is Windows-only and
    unresolvable for the type checkers); WSL prefers `wslview` (falls back to
    `wsl-open`) so the path opens inside the Windows file manager instead of
    a desktop browser; macOS uses `open`; plain Linux uses `xdg-open`
    (honours the user's default file manager). Servers without a desktop
    simply log the failure.
    """
    system = platform.system()
    if system == "Windows":
        command = ["cmd", "/c", "start", "", str(path)]
    elif system == "Darwin":
        command = ["open", str(path)]
    elif "microsoft-standard-WSL2" in platform.uname().release:
        opener = "wslview" if shutil.which("wslview") is not None else "wsl-open"
        command = [opener, str(path)]
    else:
        command = ["xdg-open", str(path)]
    try:
        subprocess.Popen(  # pylint: disable=consider-using-with
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        log.warning("Server: open failed path='%s' error='%s'", path, exc)


def _optional_json(path: Path) -> dict[str, Any]:
    """Best-effort JSON dict load; corrupt/unreadable files degrade to {}.

    A missing file is the normal pre-step state (e.g. image/analysis has not
    run yet) and stays silent; only an actually corrupt/unreadable file warns.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        log.warning("Server: file='%s' unreadable error='%s'; using empty object", path.name, exc)
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError alike
        log.warning("Server: file='%s' invalid JSON error='%s'; using empty object", path.name, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _account_character(account_base: Path) -> str:
    """The account's character name for the homepage card.

    Scans the account's seasons: the season config's character_name wins,
    else the name analyzed into image/analysis/character.json. Empty when
    no season carries one.
    """
    fallback = ""
    for season_dir in sorted(account_base.iterdir() if account_base.is_dir() else []):
        if not (season_dir / "config.json").is_file():
            continue
        cfg = _optional_json(season_dir / "config.json")
        name = str(cfg.get("character_name") or "").strip()
        if name:
            return name
        analysis = _optional_json(season_dir / "image" / "analysis" / "character.json")
        fallback = fallback or str(analysis.get("name") or "").strip()
    return fallback


def _character_images(base: Path, root: Path) -> list[Path]:
    """Every `char-*` image of the account across ALL its seasons, newest
    first (the account's character pool; the thumbnail serves the head).

    Season dirs are any named subdirectory carrying a config.json. Images
    only: season dirs also hold .json/.txt artifacts, and a stray
    char-notes.txt must not count as the character image.
    """

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:  # deleted between glob and stat: sort it last
            return 0.0

    candidates: list[Path] = []
    for season_dir in (d for d in base.iterdir() if (d / "config.json").is_file()):
        image_dir = season_dirs(root, base.name, season_dir.name)["image"]
        candidates.extend(p for p in image_dir.glob("char-*") if p.suffix.lower() in IMAGE_SUFFIXES)
    return [p for p in sorted(candidates, key=_mtime, reverse=True) if p.is_file()]


def _character_image(base: Path, root: Path) -> Path | None:
    """The account's newest `char-*` image (the homepage thumbnail file)."""
    images = _character_images(base, root)
    return images[0] if images else None


def _stat_mtime(path: Path) -> float:
    """st_mtime of *path*, 0.0 when unreadable (gone between listings is a
    non-signal, not an error)."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _newest_mtime(base: Path) -> float:
    """Recency of an account workspace: the newest mtime among the entries of
    its season folders plus the account directory's own entries - the first
    two levels a plain `ls` walk shows (what the account listing and then a
    season listing expose). Deeper activity (image/analysis, video/raw) does
    not reorder the cards on its own. Unreadable entries simply do not count."""
    newest = _stat_mtime(base)
    try:
        entries = list(base.iterdir())
    except OSError:  # gone between glob and stat: not a recency signal
        return newest
    for entry in entries:
        newest = max(newest, _stat_mtime(entry))
        if entry.is_dir():
            with contextlib.suppress(OSError):
                for child in entry.iterdir():
                    newest = max(newest, _stat_mtime(child))
    return newest


def _character_tint(path: Path) -> str:
    """A subtle card tint derived from the image: its average color with the
    saturation pushed and the lightness clamped so dark photos and flat gray
    shots still yield a visible hue. Returns "#rrggbb", "" when undecodable."""
    try:
        import colorsys

        import numpy as np
        from PIL import Image

        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((24, 24))
            pixels = np.asarray(im)
        if pixels.size == 0:
            return ""
        red, green, blue = (float(channel) for channel in pixels.mean(axis=(0, 1)) / 255)
        hue, light, sat = colorsys.rgb_to_hls(red, green, blue)
        sat = min(1.0, sat * 2.2 + 0.1)
        light = min(0.72, max(0.34, light))
        red, green, blue = colorsys.hls_to_rgb(hue, light, sat)
        return f"#{round(red * 255):02x}{round(green * 255):02x}{round(blue * 255):02x}"
    except (OSError, ValueError):
        return ""


# (path -> (mtime, size, tint)): the homepage polls /projects regularly and
# the character images rarely change, so re-decoding them on every list is
# pure waste. Keyed on mtime+size, so a replaced/edited image re-tints.
_TINT_CACHE: dict[str, tuple[float, int, str]] = {}
_TINT_CACHE_LOCK = threading.Lock()


def _character_tint_cached(path: Path) -> str:
    try:
        stat = path.stat()
        fresh = (stat.st_mtime, stat.st_size)
    except OSError:
        return _character_tint(path)
    key = str(path)
    with _TINT_CACHE_LOCK:
        hit = _TINT_CACHE.get(key)
        if hit is not None and (hit[0], hit[1]) == fresh:
            return hit[2]
    tint = _character_tint(path)
    with _TINT_CACHE_LOCK:
        _TINT_CACHE[key] = (*fresh, tint)
    return tint


def create_app(project_root: Path, show_hidden: bool = False) -> FastAPI:

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        # the workflow executor threads are NOT daemons: without this an
        # in-flight run keeps submitting work after the app stops and the
        # process waits for them (Ctrl+C appears to do nothing)
        yield
        aborts = registry.abort_all()
        if aborts:
            log.info("Server: shutdown cancelled in-flight runs=%d", aborts)

    app = FastAPI(title="socials", version=app_version, lifespan=lifespan)
    app.state.project_root = str(project_root)
    # honour the stored ffmpeg override at startup; env still wins when set
    try:
        project = config.load_project_config(project_root)
        ffmpeg_tools.set_tool_path(os.environ.get("SOCIALS_FFMPEG_PATH") or project.ffmpeg_path)
        # the codec settings must match the stored config at startup: the
        # dlss step derives its encoder/rate from them every run + status page
        ffmpeg_tools.set_codecs(project.codecs)
    except (ConfigError, OSError, ValueError):
        pass  # no/invalid config yet: defaults stand until settings save
    registry = RunRegistry(project_root)
    app.state.registry = registry
    app.state.run_locks = {}
    app.state.in_flight = set()
    # global work queue: pending runs across every account/season, drained
    # serially (one run at a time) by a single worker task; in-memory only
    app.state.queue = []
    app.state.queue_busy = False
    api_key = os.environ.get("SOCIALS_API_KEY", "")

    def _queue_holds(key: tuple[str, str]) -> bool:
        """True when a pending/running queue item still targets this season.

        Queued items register their season in in_flight (like direct runs) so
        delete/copy stay 409-busy; this is the shared release predicate that
        keeps the flag only while something is actually waiting or running.
        """
        return any((item["account"], item["season"]) == key and item["status"] in ("pending", "running") for item in app.state.queue)

    @app.middleware("http")
    async def auth(request: Request, call_next: Any):  # type: ignore[no-untyped-def]
        path = request.url.path
        # enforce auth on API routes only; the SPA at / must load without a header
        if api_key and path.startswith(API_PREFIX) and not path.startswith(f"{API_PREFIX}/health"):
            supplied = request.headers.get("authorization", "")
            if supplied != f"Bearer {api_key}":
                # JSONResponse so Starlette reports 401 directly instead of a 500
                return JSONResponse({"detail": "missing or invalid bearer token"}, status_code=401)
        return await call_next(request)

    def _hidden_visibility(show_all: bool | None) -> bool:
        """Hidden (`_`-prefixed) project visibility for one request: the
        show_all query override (the topbar filter toggle) wins when present,
        else the server's `--all` startup default applies."""
        return show_hidden if show_all is None else show_all

    @app.get(f"{API_PREFIX}/health", response_model=models.HealthResponse)
    async def health() -> models.HealthResponse:
        llm_ok = False
        try:
            project = config.load_project_config(Path(app.state.project_root))
            llm_ok = await asyncio.to_thread(llm_tools.ping, project.llm)
        except (ConfigError, OSError, ValueError):
            pass  # no config, broken config, or broken LLM endpoint: report offline
        return models.HealthResponse(llm_reachable=llm_ok, show_hidden=show_hidden)

    @app.get(f"{API_PREFIX}/projects")
    async def list_projects(show_all: bool | None = Query(default=None)) -> list[dict[str, Any]]:
        root = Path(app.state.project_root)
        bases = []
        for entry in sorted(root.glob("*/config.json")):
            base = entry.parent
            if base.name.startswith("_") and not _hidden_visibility(show_all):
                continue  # underscore-prefixed accounts follow the filter toggle
            bases.append(base)

        # image decoding + video-dir globs are blocking file work: one thread
        def _meta() -> list[tuple[str, int, float]]:
            out = []
            for base in bases:
                image = _character_image(base, root)
                tint = _character_tint_cached(image) if image else ""
                # delivered final videos: every mp4 in a season's video/ dir
                finals = sum(len(list(season.glob("video/*.mp4"))) for season in (b.parent for b in base.glob("*/config.json")))
                out.append((tint, finals, _newest_mtime(base)))
            return out

        meta = await asyncio.to_thread(_meta)
        # newest first: a project's recency is the newest mtime among its
        # season folders' entries (the first two levels), so freshly worked-on
        # projects surface at the top; account name breaks ties deterministically
        ordered = sorted(zip(bases, meta, strict=True), key=lambda pair: (-pair[1][2], pair[0].name))
        cards = [
            {
                "account": base.name,
                "path": str(base),
                "character": _account_character(base),
                "tint": tint,
                "final_videos": finals,
            }
            for base, (tint, finals, _mtime) in ordered
        ]
        log.info("View: cards=%d", len(cards))
        return cards

    @app.post(f"{API_PREFIX}/projects", response_model=models.MessageResponse)
    async def list_or_create(body: dict[str, Any]) -> models.MessageResponse:
        del body
        return models.MessageResponse(message="use POST /projects/{account}/init to create seasons")

    @app.post(f"{API_PREFIX}/projects/{{account}}/reveal", response_model=models.MessageResponse)
    async def reveal_project(account: str) -> models.MessageResponse:
        """Open the account's project directory in the desktop file manager
        (the homepage card's path row calls this)."""
        try:
            account_name = config.validate_name(account, "account")
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        base = Path(app.state.project_root) / account_name
        if not base.is_dir():
            raise HTTPException(status_code=404, detail=f"account not found: {account_name}")
        await asyncio.to_thread(_open_in_file_manager, base)
        return models.MessageResponse(message=f"opened {base}")

    @app.post(f"{API_PREFIX}/projects/{{account}}/{{season}}/view", response_model=models.MessageResponse)
    async def view_season(account: str, season: str) -> models.MessageResponse:
        """Record that the user opened this season (client pings it when a
        project opens from the homepage); the run log keeps the trail."""
        try:
            account_name = config.validate_name(account, "account")
            season_name = config.validate_season(season)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        log.info("View: project='%s/%s'", account_name, season_name)
        return models.MessageResponse(message=f"viewing {account_name}/{season_name}")

    @app.get(f"{API_PREFIX}/projects/{{account}}/character")
    async def get_character(account: str) -> FileResponse:
        """Account-level character image: newest `char-*` image across seasons.

        Used for account-card thumbnails; 404 when the account has none yet.
        """
        base = Path(app.state.project_root) / account
        if not (base / "config.json").is_file():
            raise HTTPException(status_code=404, detail=f"account not found: {account}")
        path = _character_image(base, Path(app.state.project_root))
        if path is None:
            raise HTTPException(status_code=404, detail="no character image for this account")
        return FileResponse(path)

    @app.get(f"{API_PREFIX}/characters", response_model=list[models.CharacterItem])
    async def list_characters(show_all: bool | None = Query(default=None)) -> list[models.CharacterItem]:
        """Every character artwork across ALL visible accounts, newest first:
        the create form reuses one instead of uploading a new image. A
        character's name comes from its season config (character_name), the
        character analysis (image/analysis/character.json), or the
        `char-<stem>` identity; duplicates (account, name) collapse to the
        newest artwork. Each entry carries the account and the root-relative
        image path (the account comes from the first path segment)."""
        root = Path(app.state.project_root)

        def _collect() -> list[tuple[float, models.CharacterItem]]:
            found: list[tuple[float, models.CharacterItem]] = []
            for entry in sorted(root.glob("*/config.json")):
                base = entry.parent
                if base.name.startswith("_") and not _hidden_visibility(show_all):
                    continue
                for path in _character_images(base, root):
                    rel = path.relative_to(root)
                    season = base / rel.parts[1]
                    cfg_name = str(_optional_json(season / "config.json").get("character_name") or "").strip()
                    analysis = _optional_json(season / "image" / "analysis" / "character.json")
                    analysis_name = str(analysis.get("name") or "").strip()
                    stem = path.stem.removeprefix("char-") or path.stem
                    name = cfg_name or analysis_name or stem
                    item = models.CharacterItem(name=name, account=rel.parts[0], image=str(rel))
                    try:
                        found.append((path.stat().st_mtime, item))
                    except OSError:  # deleted between scan and stat: last
                        found.append((0.0, item))
            return found

        entries = sorted(await asyncio.to_thread(_collect), key=lambda item: item[0], reverse=True)
        seen: set[tuple[str, str]] = set()
        unique: list[models.CharacterItem] = []
        for _, item in entries:
            key = (item.account, item.name)
            if key in seen:
                continue
            seen.add(key)
            unique.append(item)
        return unique

    @app.get(f"{API_PREFIX}/tela/models")
    async def list_tela_models(models_dir: str = "") -> dict[str, list[str]]:
        """Checkpoint and lora filenames for the local backend's dropdowns.

        Lists `<models_dir>/diffusion_models/*.safetensors` and
        `<models_dir>/loras/*.safetensors` so the provider panels can offer
        the model folder's real contents. The folder comes from user input
        (the `tela_models_dir` season field), so this is a read-only listing
        of any readable directory; a missing folder 404s and the UI keeps
        the stored value.
        """
        if not models_dir:
            raise HTTPException(status_code=404, detail="tela models folder not found: (empty)")
        base = Path(models_dir).expanduser()
        if not base.is_dir():
            raise HTTPException(status_code=404, detail=f"tela models folder not found: {models_dir}")

        def _names(sub: str) -> list[str]:
            return sorted(path.name for path in (base / sub).glob("*.safetensors"))

        return {
            "models": await asyncio.to_thread(_names, "diffusion_models"),
            "loras": await asyncio.to_thread(_names, "loras"),
        }

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons", response_model=list[models.SeasonSummary])
    async def list_seasons(account: str) -> list[models.SeasonSummary]:
        base = Path(app.state.project_root) / account
        if not (base / "config.json").is_file():
            raise HTTPException(status_code=404, detail=f"account not found: {account}")
        rows: list[models.SeasonSummary] = []
        for cfg_path in sorted(base.glob("*/config.json")):
            season = cfg_path.parent.name
            mode = "audio"
            # an unreadable/corrupt config falls back to audio mode rather
            # than failing the whole list
            with contextlib.suppress(ConfigError, OSError, ValueError):
                mode = config.load_season_config(Path(app.state.project_root), account, season).mode
            has_final = next((cfg_path.parent / "video").glob("*.mp4"), None) is not None
            rows.append(models.SeasonSummary(id=season, mode=mode, has_final_video=has_final))
        return rows

    @app.get(f"{API_PREFIX}/seasons/active", response_model=list[models.RunStatus])
    async def list_active_runs() -> list[models.RunStatus]:
        """Every queued/running run (progress carried) across all accounts;
        the workspace picks up in-flight runs the client did not start."""
        return [run for run in registry.snapshot() if run.status in ("queued", "running")]

    @app.delete(f"{API_PREFIX}/projects/{{account}}", response_model=models.MessageResponse)
    async def delete_project(account: str, confirm: str, request: Request) -> models.MessageResponse:
        """Remove an account dir; typed confirm param, 409 while any run is in flight."""
        try:
            account_name = config.validate_name(account, "account")
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if confirm != account_name:
            raise HTTPException(status_code=400, detail=f"confirm must equal '{account_name}'")
        base = Path(app.state.project_root) / account_name
        if not base.is_dir():
            raise HTTPException(status_code=404, detail=f"account not found: {account_name}")
        in_flight: set[tuple[str, str]] = request.app.state.in_flight
        if any(acc == account_name for acc, _ in in_flight):
            raise HTTPException(status_code=409, detail=f"account {account_name} has a run in flight")
        await asyncio.to_thread(shutil.rmtree, base)
        return models.MessageResponse(message=f"deleted account {account_name}")

    @app.delete(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}",
        response_model=models.MessageResponse,
    )
    async def delete_season(account: str, season: str, confirm: str, request: Request) -> models.MessageResponse:
        """Remove a season dir; typed confirm param, 409 while its run is in flight."""
        try:
            season_id = config.validate_season(season)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if confirm != season_id:
            raise HTTPException(status_code=400, detail=f"confirm must equal '{season_id}'")
        dirs = _season_dirs(request, account, season_id)
        in_flight: set[tuple[str, str]] = request.app.state.in_flight
        if (account, season_id) in in_flight:
            raise HTTPException(status_code=409, detail=f"season {account}/{season_id} is busy; wait for the run")
        await asyncio.to_thread(shutil.rmtree, dirs["base"])
        return models.MessageResponse(message=f"deleted season {account}/{season_id}")

    @app.post(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/copy",
        response_model=models.MessageResponse,
    )
    async def copy_season(account: str, season: str, body: models.SeasonCopyRequest, request: Request) -> models.MessageResponse:
        """Duplicate a season without re-running the LLM (PLAN-UI phase 7).

        Copies config.json plus prompt/image/analysis dirs; audio/video and
        the LLM-audit trail are opt-in flags. Season-name references inside
        the copied config are rewritten to the target id.
        """
        root = Path(app.state.project_root)
        try:
            src = config.validate_season(season)
            target = config.validate_season(body.target)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _season_dirs(request, account, src)  # 404 when the source season is missing
        dst_base = root / account / target
        if dst_base.exists():
            raise HTTPException(status_code=409, detail=f"season {account}/{target} exists")
        in_flight: set[tuple[str, str]] = request.app.state.in_flight
        if (account, src) in in_flight:
            raise HTTPException(status_code=409, detail=f"season {account}/{src} is busy")

        def _copy() -> None:
            dst_base.mkdir(parents=True, exist_ok=True)
            src_dirs = season_dirs(root, account, src)
            dirs = season_dirs(root, account, target)
            copy_dirs: list[str] = [key for key in dirs if key in _COPY_ALWAYS_DIRS]
            if body.copy_audio:
                copy_dirs.append("audio")  # includes audio/analysis
            else:
                # keep audio/analysis (episodes.json drives prompts/video);
                # the empty audio/ parent this creates is harmless
                copy_dirs.append("analysis")
            if body.copy_video:
                copy_dirs.append("video")
            for key in copy_dirs:
                if src_dirs[key].is_dir():
                    shutil.copytree(src_dirs[key], dirs[key])
            shutil.copy2(src_dirs["base"] / "config.json", dirs["base"] / "config.json")
            # season ids embed in artifact filenames (s01-e01.txt, acc-s01-song.mp3).
            # list() the tree first (renaming during a lazy rglob can skip
            # entries) and rewrite only the first token occurrence, so a name
            # that already carries the target id is never rewritten twice
            prefix = f"{src}-"
            for key in copy_dirs:
                for path in sorted(dirs[key].rglob("*"), key=lambda p: len(p.parts), reverse=True):
                    if not path.is_file() or prefix not in path.name:
                        continue
                    rewritten = path.name.replace(prefix, f"{target}-", 1)
                    path.rename(path.with_name(rewritten))
            # rewrite the copied config to the new season identity (the season
            # id itself lives in the directory name; song_file embeds it).
            # the replacement must match the rename loop above ("{src}-" ->
            # "{target}-"), else the config keeps pointing at an old name the
            # rename loop already changed on disk
            data = config.load_json(dst_base / "config.json")
            if isinstance(data.get("season"), str):
                data["season"] = target
            song_file = data.get("song_file")
            if isinstance(song_file, str) and f"{src}-" in song_file:
                data["song_file"] = song_file.replace(f"{src}-", f"{target}-")
            config.save_config(dst_base / "config.json", data)

        await asyncio.to_thread(_copy)
        return models.MessageResponse(message=f"copied season {account}/{src} -> {target}")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/export")
    async def export_season(
        account: str,
        season: str,
        request: Request,
        include_manifest: bool = False,
        include_analysis: bool = False,
    ) -> Response:
        """Zip bundle of the season's prompt/caption files (PLAN-UI phase 7).

        include_manifest / include_analysis extend the bundle with the video
        manifest and audio-analysis JSON; media files stay out by default -
        the base rglob prunes the audio/, image/, and video/ media trees so
        the default bundle is small text artifacts only.
        """
        dirs = _season_dirs(request, account, season)
        base = dirs["base"]
        # media trees excluded from the text bundle; the explicitly requested
        # manifest.json (inside video/) is exempted below
        media_prefixes = ("audio/", "image/", "video/")
        include_roots = [base]
        manifest_arc = "video/manifest.json"
        if include_manifest:
            include_roots.append(dirs["video"] / "manifest.json")
        if include_analysis:
            include_roots.append(dirs["analysis"])
        buf = BytesIO()
        written: set[str] = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for root_path in include_roots:
                # every entry uses its base-relative path and is added once:
                # the manifest flag would otherwise zip it twice (once via the
                # base rglob, once flat under its bare name)
                if root_path.is_file():
                    arc = str(root_path.relative_to(base))
                    if arc not in written:
                        written.add(arc)
                        zf.write(root_path, arc)
                elif root_path.is_dir():
                    for path in sorted(root_path.rglob("*")):
                        if not path.is_file():
                            continue
                        arc = str(path.relative_to(base))
                        if arc.startswith("image/") and not arc.endswith(".json"):
                            continue
                        if arc.startswith("video/") and arc != manifest_arc:
                            continue
                        # audio/analysis is JSON artefacts, not media: the
                        # include_analysis flag keeps exactly that subtree
                        if not include_manifest and arc.startswith(media_prefixes) and not (include_analysis and arc.startswith("audio/analysis/")):
                            continue
                        if arc not in written:
                            written.add(arc)
                            zf.write(path, arc)
        if not buf.getbuffer():
            raise HTTPException(status_code=404, detail="nothing to export in this season yet")
        zip_name = f"{account}-{season}-export.zip"
        return Response(
            buf.getvalue(),
            media_type="application/zip",
            headers={"content-disposition": f'attachment; filename="{zip_name}"'},
        )

    @app.get(f"{API_PREFIX}/dashboard", response_model=list[models.AccountSummary])
    async def dashboard(show_all: bool | None = Query(default=None)) -> list[models.AccountSummary]:
        """Aggregate counts across accounts in one call (PLAN-UI phase 7).

        Reads manifests/episodes directly instead of per-season /status fan-out.
        """
        rows: list[models.AccountSummary] = []
        root = Path(app.state.project_root)
        for entry in sorted(root.glob("*/config.json")):
            account_name = entry.parent.name
            if account_name.startswith("_") and not _hidden_visibility(show_all):
                continue  # same hidden-account rule as the projects listing
            summary = models.AccountSummary(account=account_name)
            for season_base in sorted(entry.parent.glob("*/config.json")):
                summary.seasons += 1
                episodes_path = season_base.parent / "audio" / "analysis" / "episodes.json"
                if episodes_path.is_file():
                    data = _optional_json(episodes_path)
                    summary.episodes_total += len([e for e in data.get("episodes", []) if isinstance(e, dict)])
                # seasons without a video dir yet have no manifest; that is a
                # normal state, so only warn on real read/parse failures
                manifest_path = season_base.parent / "video" / "manifest.json"
                manifest = _optional_json(manifest_path) if manifest_path.is_file() else {}
                for value in (manifest.get("entries") or {}).values():
                    if isinstance(value, dict) and value.get("status") == "completed":
                        summary.videos_done += 1
            summary.failed_runs = len([run for run in registry.snapshot() if run.account == account_name and run.status == "failed"])
            rows.append(summary)
        return rows

    @app.post(f"{API_PREFIX}/projects/{{account}}/init", response_model=models.MessageResponse)
    async def init_season(account: str, body: models.InitRequest) -> models.MessageResponse:
        from app import init as init_module

        # upload endpoint returns paths relative to the project root; resolve
        # them when they don't resolve from the server's own CWD
        root = Path(app.state.project_root)

        def resolve_input(path: str) -> str:
            candidate = Path(path)
            if not candidate.is_file() and (root / candidate).is_file():
                return str(root / candidate)
            return path

        body.audio = resolve_input(body.audio) if body.audio else ""
        body.image = resolve_input(body.image)
        if body.style_image:
            body.style_image = resolve_input(body.style_image)
        if body.mode == "story" and body.total_duration <= 0:
            raise HTTPException(status_code=400, detail="story mode requires total_duration > 0")

        argv = [
            "--project-root",
            app.state.project_root,
            "--account",
            account,
            "--season",
            body.season,
            "--audio",
            body.audio,
            "--image",
            body.image,
            "--episodes",
            "auto" if body.episodes == "auto" else str(body.episodes),
            "--episode-duration",
            str(body.episode_duration),
            "--mode",
            body.mode,
            "--story-tone",
            body.story_tone,
            "--arc-style",
            body.arc_style,
            "--provider",
            body.provider,
            "--provider-model",
            body.provider_model,
            "--resolution",
            body.resolution,
            "--aspect-ratio",
            body.aspect_ratio,
            # video render backend + the tela knobs (docs/PLAN-10.md)
            "--video-backend",
            body.video_backend,
            "--tela-mode",
            body.tela_mode,
            "--tela-models-dir",
            body.tela_models_dir,
            "--tela-checkpoint",
            body.tela_checkpoint,
            "--tela-lora",
            body.tela_lora,
            "--tela-width",
            str(body.tela_width),
            "--tela-height",
            str(body.tela_height),
            "--tela-steps",
            str(body.tela_steps),
            "--tela-spark" if body.tela_spark else "--no-tela-spark",
            "--tela-upscaler" if body.tela_upscaler else "--no-tela-upscaler",
            "--tela-extra-args",
            body.tela_extra_args,
        ]
        if body.mode == "story":
            argv += ["--total-duration", str(body.total_duration)]
            if body.sound_direction:
                argv += ["--sound-direction", body.sound_direction]
        if body.style_image:
            argv += ["--style-image", body.style_image]
        if body.prompt_hints:
            argv += ["--prompt-hints", body.prompt_hints]
        if body.system_instructions:
            argv += ["--system-instructions", body.system_instructions]
        if body.prompt_instructions:
            argv += ["--prompt-instructions", body.prompt_instructions]
        if body.character_name:
            argv += ["--character-name", body.character_name]
        argv += [
            "--text-share-min",
            str(body.text_share_min),
            "--text-share-max",
            str(body.text_share_max),
            "--narrative-share-min",
            str(body.narrative_share_min),
            "--narrative-share-max",
            str(body.narrative_share_max),
            "--cuts-min",
            str(body.cuts_min),
            "--cuts-max",
            str(body.cuts_max),
            "--character-min",
            str(body.character_min),
            "--character-max",
            str(body.character_max),
        ]
        try:
            # off the event loop: init runs ffmpeg work (normalize/probe) that
            # would otherwise stall every other request for seconds
            code = await asyncio.to_thread(init_module.main, argv)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if code not in (0, config.EXIT_REUSED):
            raise HTTPException(status_code=400, detail="init failed (see server log)")
        return models.MessageResponse(message=f"initialized {account}/{body.season}")

    @app.post(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/upload",
        response_model=models.UploadListResponse,
    )
    async def upload_files(account: str, season: str, request: Request) -> models.UploadListResponse:
        """Multipart upload of audio/image/style_image files (PLAN-UI phase 2).

        Writes into the season dirs following the init.py naming convention so
        the returned paths can be passed straight to the init endpoint. Works
        before the season exists: season dirs are created on demand.
        """
        try:
            account_name = config.validate_name(account, "account")
            season_id = config.validate_season(season)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        form = await request.form()
        items = [(key, value) for key, value in form.multi_items() if isinstance(value, UploadFile) and value.filename]
        if not items:
            raise HTTPException(status_code=400, detail="no files uploaded")
        root = Path(app.state.project_root)
        dirs = season_dirs(root, account_name, season_id)
        dirs["audio"].mkdir(parents=True, exist_ok=True)
        dirs["image"].mkdir(parents=True, exist_ok=True)
        results: list[models.UploadResponse] = []
        # validate every field BEFORE storing anything: a 400 in the middle of
        # the store loop would leave earlier files on disk (and a persisted
        # char-<stem> image is picked up by the thumbnail scan)
        targets: list[tuple[str, UploadFile, Path]] = []
        for field, upload in items:
            if field not in ("audio", "image", "style_image", "watermark"):
                msg = f"unknown upload field {field!r}: expected audio, image, style_image or watermark"
                raise HTTPException(status_code=400, detail=msg)
            suffix = Path(upload.filename or "").suffix.lower()
            allowed = AUDIO_SUFFIXES if field == "audio" else IMAGE_SUFFIXES
            if suffix not in allowed:
                msg = f"unsupported extension {suffix!r} for {field}: expected one of {sorted(allowed)}"
                raise HTTPException(status_code=400, detail=msg)
            if field == "audio":
                dst = dirs["audio"] / f"{account_name}-{season_id}-song{suffix}"
            elif field == "image":
                # init normalizes uploads to char-<source-stem>.jpg: an upload
                # already using that shape would silently overwrite a previous
                # character image, so carry the uploaded stem through
                stem = Path(upload.filename or "").stem.strip() or "upload"
                dst = dirs["image"] / f"char-{stem}{suffix}"
            elif field == "watermark":
                # one fixed name: re-uploads replace the season's watermark
                dst = dirs["image"] / f"watermark{suffix}"
            else:
                stem_style = Path(upload.filename or "").stem.strip() or "upload"
                dst = dirs["image"] / f"style-{stem_style}{suffix}"
            targets.append((field, upload, dst))
        for field, upload, dst in targets:
            size = await _store_upload(upload, dst)
            results.append(models.UploadResponse(field=field, path=str(dst.relative_to(root)), size=size))
        return models.UploadListResponse(uploads=results)

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/config")
    async def get_season_config(account: str, season: str, request: Request) -> dict[str, Any]:
        root = Path(app.state.project_root)
        dirs = _season_dirs(request, account, season)
        try:
            cfg = config.load_season_config(root, account, season)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        del dirs
        return {
            "provider": cfg.provider,
            "provider_model": cfg.provider_model,
            "resolution": cfg.resolution,
            "aspect_ratio": cfg.aspect_ratio,
            # video render backend + the tela knobs (docs/PLAN-10.md)
            "video_backend": cfg.video_backend,
            "tela_mode": cfg.tela_mode,
            "tela_models_dir": cfg.tela_models_dir,
            "tela_checkpoint": cfg.tela_checkpoint,
            "tela_lora": cfg.tela_lora,
            "tela_width": cfg.tela_width,
            "tela_height": cfg.tela_height,
            "tela_steps": cfg.tela_steps,
            "tela_spark": cfg.tela_spark,
            "tela_upscaler": cfg.tela_upscaler,
            "tela_extra_args": cfg.tela_extra_args,
            "episode_count": cfg.episode_count,
            "episode_duration": cfg.episode_duration,
            # story mode (docs/PLAN-9.md): the UI hides audio-driven controls
            # and shows the derived episode plan from these
            "mode": cfg.mode,
            "story_total_duration": cfg.story_total_duration,
            "story_tone": cfg.story_tone,
            "sound_direction": cfg.sound_direction,
            "arc_style": cfg.arc_style,
            "prompt_hints": cfg.prompt_hints,
            "system_instructions": cfg.system_instructions,
            "prompt_instructions": cfg.prompt_instructions,
            "text_share_min": cfg.text_share_min,
            "text_share_max": cfg.text_share_max,
            "narrative_share_min": cfg.narrative_share_min,
            "narrative_share_max": cfg.narrative_share_max,
            "cuts_min": cfg.cuts_min,
            "cuts_max": cfg.cuts_max,
            "character_min": cfg.character_min,
            "character_max": cfg.character_max,
            # pre-dlss seasons have no dlss keys on disk; the loaded config
            # already carries the defaults, so the UI never sees undefined
            "dlss_ops": cfg.dlss_ops,
            "dlss_vsr_scale": cfg.dlss_vsr_scale,
            "dlss_fg_factor": cfg.dlss_fg_factor,
            "dlss_nr_intensity": cfg.dlss_nr_intensity,
            "dlss_nr_colour": cfg.dlss_nr_colour,
            "dlss_nr_local_tone": cfg.dlss_nr_local_tone,
            "dlss_nr_skin_structure": cfg.dlss_nr_skin_structure,
            "watermark_enabled": cfg.watermark_enabled,
            "watermark_image": cfg.watermark_image,
            "watermark_position": cfg.watermark_position,
            "watermark_scale": cfg.watermark_scale,
            "watermark_opacity": cfg.watermark_opacity,
            "watermark_padding": cfg.watermark_padding,
            "song": cfg.song,
            "song_file": cfg.song_file,
        }

    @app.put(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/config",
        response_model=models.MessageResponse,
    )
    async def put_season_config(account: str, season: str, body: models.SeasonConfigRequest, request: Request) -> models.MessageResponse:
        dirs = _season_dirs(request, account, season)
        path = dirs["base"] / "config.json"
        try:
            data = config.load_json(path)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=f"unreadable season config: {exc}") from exc
        # only fields the caller actually sent are updated on disk: a partial
        # PUT must not reset the omitted ones to their model defaults
        updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
        # pylint: disable=protected-access
        try:
            # validate the MERGED view, not just the sent keys: the min<=max
            # tweak pairs and the story ceil(total/episode_duration) check are
            # cross-field, so a one-sided edit that breaks them must 400 here
            # instead of bricking every later load_season_config
            config._validate_season_fields(path, {**data, **updates})
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        data.update(updates)
        await asyncio.to_thread(config.save_config, path, data)
        return models.MessageResponse(message=f"updated {account}/{season} config")

    @app.get(f"{API_PREFIX}/defaults")
    async def get_defaults() -> dict[str, Any]:
        """Effective project defaults: the hardcoded SeasonConfig values with
        the defaults.json overrides on top. These are the "set default" and
        "reset" targets of the new-project form and the dlss/watermark tabs."""
        return config.default_season_values(Path(app.state.project_root))

    @app.put(f"{API_PREFIX}/defaults", response_model=models.MessageResponse)
    async def put_defaults(body: models.DefaultsRequest) -> models.MessageResponse:
        root = Path(app.state.project_root)
        updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
        # pylint: disable=protected-access
        try:
            # validate the MERGED view: the tweaks min<=max pairs are
            # cross-field, so a one-sided edit must 400 here
            config._validate_season_fields(
                config.defaults_path(root),
                {**config.default_season_values(root), **updates},
            )
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await asyncio.to_thread(config.save_defaults, root, updates)
        return models.MessageResponse(message="updated defaults")

    @app.get(f"{API_PREFIX}/settings")
    async def get_settings() -> dict[str, Any]:
        """Project llm + compute + codec config as stored on disk (env overrides win)."""
        data = _optional_json(Path(app.state.project_root) / "config.json")
        llm = data.get("llm")
        llm = llm if isinstance(llm, dict) else {}
        codecs = data.get("codecs")
        codecs = codecs if isinstance(codecs, dict) else {}

        def _as_int(value: Any, fallback: int) -> int:
            # a hand-edited or corrupt stored value must not 500 the page
            try:
                return int(value)
            except (TypeError, ValueError):
                return fallback

        # `or` (not a dict default): a stored null must read as "unset", never
        # as the literal string "None"
        return {
            "model": str(llm.get("model") or config.DEFAULT_LLM_MODEL),
            "base_url": str(llm.get("base_url") or config.DEFAULT_LLM_BASE_URL),
            "api_key": str(llm.get("api_key_fallback") or ""),
            "api_key_env": str(llm.get("api_key_env") or config.DEFAULT_LLM_API_KEY_ENV),
            "device": str(data.get("device") or data.get("asr_device") or config.DEFAULT_DEVICE),
            "ffmpeg_path": str(data.get("ffmpeg_path") or config.DEFAULT_FFMPEG_PATH),
            "codec": str(codecs.get("codec") or config.DEFAULT_CODEC_NAME),
            "codec_hw": bool(codecs.get("hw", config.DEFAULT_CODEC_HW)),
            "codec_quality": _as_int(codecs.get("quality"), config.DEFAULT_CODEC_QUALITY),
        }

    @app.put(f"{API_PREFIX}/settings", response_model=models.MessageResponse)
    async def put_settings(body: models.SettingsRequest) -> models.MessageResponse:
        path = Path(app.state.project_root) / "config.json"
        data = _optional_json(path)
        # repair ANY wrong version ("1", 0, future 99): _check_version demands
        # exact equality, so a persisted wrong version keeps failing loads
        if data.get("version") != config.CONFIG_VERSION:
            data["version"] = config.CONFIG_VERSION
        llm = data.get("llm")
        codecs = data.get("codecs")
        llm = dict(llm) if isinstance(llm, dict) else {}
        codecs = dict(codecs) if isinstance(codecs, dict) else {}
        # partial updates: every omitted field keeps the stored value. An
        # explicit null in the body counts as "not supplied" too, otherwise a
        # null would be persisted and read back as the string "None"/False
        updates = {key: value for key, value in body.model_dump(exclude_unset=True).items() if value is not None}
        for key in ("model", "base_url"):
            if key in updates:
                llm[key] = updates[key]
        if "api_key" in updates:
            llm["api_key_fallback"] = updates["api_key"]
        if "device" in updates:
            # rename of asr_device; the legacy key is migrated on save
            data.pop("asr_device", None)
            data["device"] = updates["device"]
        if "ffmpeg_path" in updates:
            data["ffmpeg_path"] = updates["ffmpeg_path"]
        # codecs: canonical 3-key block; a supplied codec field rewrites the
        # whole block (dropping legacy encoder/crf keys), omitted codec fields
        # keep their stored values, and an untouched block stays as-is
        codec_fields = {"codec": "codec", "codec_hw": "hw", "codec_quality": "quality"}
        supplied = {stored: updates[body_key] for body_key, stored in codec_fields.items() if body_key in updates}
        if supplied:
            codecs = {
                "codec": supplied.get("codec", codecs.get("codec") or config.DEFAULT_CODEC_NAME),
                "hw": supplied.get("hw", codecs.get("hw", config.DEFAULT_CODEC_HW)),
                "quality": supplied.get("quality", codecs.get("quality", config.DEFAULT_CODEC_QUALITY)),
            }
        data["llm"] = llm
        data["codecs"] = codecs
        # save FIRST: a failed write must not leave the live tool path/codecs
        # applied while the config on disk still says otherwise
        await asyncio.to_thread(config.save_config, path, data)
        # apply immediately (and drop the cached encoder probe) so the new
        # settings affect workflows without a server restart; env still wins
        # over the stored ffmpeg override, matching the startup resolution
        ffmpeg_tools.set_tool_path(os.environ.get("SOCIALS_FFMPEG_PATH") or str(data.get("ffmpeg_path") or ""))
        ffmpeg_tools.set_codecs(
            config.CodecConfig(
                codec=str(codecs.get("codec") or config.DEFAULT_CODEC_NAME),
                hw=bool(codecs.get("hw", config.DEFAULT_CODEC_HW)),
                quality=int(codecs.get("quality", config.DEFAULT_CODEC_QUALITY)),
            )
        )
        return models.MessageResponse(message="saved settings (env overrides still win): llm + compute + codecs")

    @app.post(f"{API_PREFIX}/settings/test", response_model=models.HealthResponse)
    async def test_settings(body: models.SettingsRequest) -> models.HealthResponse:
        """Reachability of the LLM the caller is looking at, drafted values included.

        GET /health answers for the STORED config, so pressing "test connection"
        after typing a new endpoint would report on the previous one. The same
        partial-override rules as PUT /settings apply here, minus the write: an
        omitted field keeps the stored value. A drafted endpoint/model wins over
        the env override too, because it is what the caller asked to test; the
        api key keeps its usual env-first resolution (LlmConfig.api_key).
        """
        try:
            llm = config.load_project_config(Path(app.state.project_root)).llm
        except (ConfigError, OSError, ValueError):
            # no/broken project config: test the drafted values against the defaults
            llm = config.LlmConfig()
        drafted = {"model": body.model, "base_url": body.base_url, "api_key_fallback": body.api_key}
        llm = replace(llm, **{name: value for name, value in drafted.items() if value is not None})
        llm_ok = await asyncio.to_thread(llm_tools.ping, llm)
        return models.HealthResponse(llm_reachable=llm_ok)

    @app.get(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/status",
        response_model=models.SeasonStatus,
    )
    async def season_status(account: str, season: str, request: Request) -> models.SeasonStatus:
        dirs = _season_dirs(request, account, season)
        episodes_path = dirs["analysis"] / "episodes.json"
        episodes: list[models.EpisodeStatus] = []
        # episodes generated before wire capture never wrote response sidecars;
        # rebuild them from the manifest so the UI can show requests/responses
        await asyncio.to_thread(video_tools.backfill_wire_responses, dirs, season)
        manifest_file = dirs["video"] / "manifest.json"
        manifest_entries: dict[str, Any] = {}
        if manifest_file.is_file():
            data = _optional_json(manifest_file)
            manifest_entries = {key: value for key, value in (data.get("entries") or {}).items() if isinstance(value, dict)}
        config_exists = (dirs["base"] / "config.json").is_file()
        # dlss freshness needs the season options; a missing/invalid config
        # simply reports every episode as not enhanced
        dlss_options: dict[str, Any] | None = None
        dlss_ops = config.DEFAULT_DLSS_OPS
        # story-mode surface for the UI (docs/PLAN-9.md): a missing/invalid
        # config simply reports audio mode with an empty episode plan
        season_mode = "audio"
        story_total_duration = 0.0
        episode_duration = 0.0
        episode_count = 0
        try:
            season_cfg = config.load_season_config(Path(app.state.project_root), account, season)
            dlss_options = dlss_tools.dlss_options(season_cfg)
            dlss_ops = season_cfg.dlss_ops
            season_mode = season_cfg.mode
            story_total_duration = season_cfg.story_total_duration
            episode_duration = season_cfg.episode_duration
            episode_count = season_cfg.episode_count
        except (ConfigError, OSError, ValueError):
            dlss_options = None
        if episodes_path.is_file():
            data = _optional_json(episodes_path)
            for entry in data.get("episodes", []):
                if not isinstance(entry, dict):
                    continue
                try:
                    episode = config.validate_episode(str(entry.get("id", "")))
                except ConfigError:
                    continue  # malformed id in episodes.json: skip, don't 500 the status
                try:
                    start, end = float(entry.get("start", 0)), float(entry.get("end", 0))
                except (TypeError, ValueError):
                    start = end = 0.0
                mentry = manifest_entries.get(episode) or {}
                file = str(mentry.get("file", "") or "")
                episodes.append(
                    models.EpisodeStatus(
                        id=episode,
                        start=start,
                        end=end,
                        prompt_exists=(dirs["prompt"] / f"{season}-{episode}.txt").is_file(),
                        caption_exists=(dirs["prompt"] / f"{season}-{episode}.caption.txt").is_file(),
                        dlss_exists=bool(dlss_options) and dlss_tools.episode_enhanced(dirs, dlss_options, file),
                        video=manifest_entries.get(episode),
                    )
                )
        caption_files = sorted(dirs["prompt"].glob(f"{season}-e*.caption.txt"))
        prompt_files = [p for p in sorted(dirs["prompt"].glob(f"{season}-e*.txt")) if not p.name.endswith(".caption.txt")]
        manifest_by_file = {}
        for value in manifest_entries.values():
            name = str(value.get("file", "") or "")
            if name:
                manifest_by_file[name] = value

        def _final_state(p: Path) -> tuple[str, str]:
            """[state, kind] for an mp4 in video/: the 7d concat is pipeline
            output; an unclaimed file is untracked; else its compress state."""
            if p.name == f"{season}-full.mp4":
                return "done", "full"
            entry = manifest_by_file.get(p.name)
            if entry is None:
                return "untracked", "final"  # copied in by hand or left over
            return str(entry.get("compress", "")) or "pending", "final"

        delivered = {p.name for p in dirs["video"].glob("*.mp4")}
        videos: list[dict[str, Any]] = []
        for p in sorted(dirs["video"].glob("*.mp4")):
            st, wh = _final_state(p)
            videos.append({"name": p.name, "size": p.stat().st_size, "state": st, "where": wh})
        raw_dir = dirs.get("raw")
        if raw_dir is not None and raw_dir.is_dir():
            # unfinalized provider renders are playable as soon as they land:
            # "raw" = awaiting dlss/finalize, "untracked" = no manifest entry
            for p in sorted(raw_dir.glob("*.mp4")):
                entry = manifest_by_file.get(p.name)
                if entry is not None and (entry.get("status") != "completed" or p.name in delivered):
                    continue  # entry not completed, or the final supersedes it
                state = "untracked" if entry is None else "raw"
                videos.append({"name": p.name, "size": p.stat().st_size, "state": state, "where": "raw"})
        image_analysis = {
            "character": (dirs["image_analysis"] / "character.json").is_file(),
            "style": (dirs["image_analysis"] / "style.json").is_file(),
        }
        image_files = [p for p in sorted(dirs["image"].glob("*")) if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and p.is_file()]
        # char.jpg + char-<stem>.jpg is ONE character (web upload + the copy
        # init makes from it): when a char-* exists, hide the bare char.* so
        # the image tab never shows the same picture twice
        has_char_prefixed = any(p.name.startswith("char-") for p in image_files)
        images = [{"name": p.name, "size": p.stat().st_size} for p in image_files if not (has_char_prefixed and p.name.split(".")[0] == "char")]
        from app import madmom as madmom_module

        asr_exists = any(dirs["asr"].glob("*-lyrics*.json"))
        # guides are complete only when the season bible AND every episode
        # guideline exist; partial sets keep the step red
        guides_exist = (dirs["prompt"] / f"{season}-summary.json").is_file() and all((dirs["prompt"] / f"{season}-{ep.id}-summary.json").is_file() for ep in episodes)
        return models.SeasonStatus(
            account=account,
            season=season,
            config_exists=config_exists,
            analysis_exists=episodes_path.is_file(),
            madmom_exists=(dirs["analysis"] / madmom_module.MADMOM_PATH).is_file(),
            asr_exists=asr_exists,
            mode=season_mode,
            story_total_duration=story_total_duration,
            episode_duration=episode_duration,
            episode_count=episode_count,
            episodes=episodes,
            image_analysis=image_analysis,
            images=images,
            captions_exist=bool(caption_files),
            guides_exist=guides_exist,
            prompts_exist=bool(prompt_files),
            videos=videos,
            runs=registry.list_for(account, season),
            dlss_ops=dlss_ops,
        )

    @app.post(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/runs",
        response_model=models.RunStatus,
    )
    async def start_run(account: str, season: str, body: models.RunRequest, request: Request) -> models.RunStatus:
        _season_dirs(request, account, season)
        locks: dict[tuple[str, str], asyncio.Lock] = request.app.state.run_locks
        in_flight: set[tuple[str, str]] = request.app.state.in_flight
        key = (account, season)
        if key in in_flight:
            # set synchronously below -> no TOCTOU between check and task start
            msg = f"season {account}/{season} is busy; wait for the current run"
            raise HTTPException(status_code=409, detail=msg)
        run = registry.create(body.workflow, account, season)
        in_flight.add(key)
        lock = locks.setdefault(key, asyncio.Lock())

        async def task() -> None:
            acquired = False
            try:
                await lock.acquire()
                acquired = True
                registry.update(run.id, "running")
                await asyncio.to_thread(_run_workflow, registry, request, run, body)
            finally:
                if acquired:
                    lock.release()
                # a queued item for this season keeps the busy flag until it runs
                if not _queue_holds(key):
                    in_flight.discard(key)

        asyncio.get_running_loop().create_task(task())
        return run

    @app.get(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/runs",
        response_model=list[models.RunStatus],
    )
    async def list_runs(account: str, season: str) -> list[models.RunStatus]:
        return registry.list_for(account, season)

    # --- global queue (any account/season, drained serially) ---------------

    def _queue_item(item: dict[str, Any]) -> models.QueueItem:
        return models.QueueItem(
            id=item["id"],
            account=item["account"],
            season=item["season"],
            workflow=item["workflow"],
            status=item["status"],
            error=item["error"],
            note=item["note"],
            run_id=item["run_id"],
        )

    async def _queue_drain(request: Request, only: str) -> None:
        """Drain queued items one at a time until none is pending, *only* is
        cleared, or one fails (a failure stops the queue like the run chain).

        *only* is an item id: "" runs every pending item, an id runs just it.
        """
        locks: dict[tuple[str, str], asyncio.Lock] = app.state.run_locks
        try:
            while True:
                # read app.state.queue fresh every pass: queue_clear swaps the
                # list, and items may have been added/removed mid-drain
                item = next(
                    (i for i in app.state.queue if i["status"] == "pending" and (not only or i["id"] == only)),
                    None,
                )
                if item is None:
                    break
                account, season = item["account"], item["season"]
                # options already carries the workflow field (RunRequest dump)
                body = models.RunRequest(**item["options"])
                item["status"] = "running"
                run = registry.create(body.workflow, account, season)
                item["run_id"] = run.id
                # the per-season lock keeps queue runs off direct runs of the
                # same season (and vice versa); drain order is serial anyway
                lock = locks.setdefault((account, season), asyncio.Lock())
                async with lock:
                    registry.update(run.id, "running")
                    await asyncio.to_thread(_run_workflow, registry, request, run, body)
                final = registry.runs[run.id]
                item["status"] = final.status
                item["error"] = final.error
                item["note"] = final.note
                # free the season's busy flag once nothing else waits on it
                season_key = (account, season)
                if not _queue_holds(season_key):
                    app.state.in_flight.discard(season_key)
                if final.status != "succeeded":
                    break  # stop the queue: fix, then run again
        finally:
            app.state.queue_busy = False

    def _queue_start(request: Request, only: str) -> None:
        if app.state.queue_busy:
            raise HTTPException(status_code=409, detail="the queue is already draining")
        if not any(i["status"] == "pending" and (not only or i["id"] == only) for i in app.state.queue):
            raise HTTPException(status_code=409, detail="nothing pending in the queue")
        log.info("Run: queue drain started only='%s'", only or "all")
        app.state.queue_busy = True
        asyncio.get_running_loop().create_task(_queue_drain(request, only))

    @app.get(f"{API_PREFIX}/queue", response_model=list[models.QueueItem])
    async def list_queue() -> list[models.QueueItem]:
        return [_queue_item(item) for item in app.state.queue]

    @app.post(f"{API_PREFIX}/queue", response_model=list[models.QueueItem])
    async def queue_add(request: Request, body: models.QueueAddRequest) -> list[models.QueueItem]:
        _season_dirs(request, body.account, body.season)
        for item in app.state.queue:
            if item["status"] == "pending" and item["account"] == body.account and item["season"] == body.season and item["workflow"] == body.options.workflow:
                msg = f"{body.account}/{body.season} {body.options.workflow} is already queued"
                raise HTTPException(status_code=409, detail=msg)
        item_id = uuid4().hex[:12]
        app.state.queue.append(
            {
                "id": item_id,
                "account": body.account,
                "season": body.season,
                "workflow": body.options.workflow,
                "status": "pending",
                "error": "",
                "note": "",
                "run_id": "",
                "options": body.options.model_dump(),
            }
        )
        log.info("Run: queued id='%s' account='%s' season='%s' workflow='%s'", item_id, body.account, body.season, body.options.workflow)
        # the queued season counts as busy until it runs or is removed:
        # delete/copy must 409 instead of pulling the config out from under it
        app.state.in_flight.add((body.account, body.season))
        return [_queue_item(item) for item in app.state.queue]

    @app.delete(f"{API_PREFIX}/queue", response_model=list[models.QueueItem])
    async def queue_clear() -> list[models.QueueItem]:
        # finished and pending items go; an in-flight one stays until its
        # worker writes its final outcome (the UI drops it on the next poll)
        cleared = [i for i in app.state.queue if i["status"] != "running"]
        app.state.queue = [i for i in app.state.queue if i["status"] == "running"]
        log.info("Run: queue cleared items=%d", len(cleared))
        for item in cleared:
            key = (item["account"], item["season"])
            if not _queue_holds(key):
                app.state.in_flight.discard(key)
        return [_queue_item(item) for item in app.state.queue]

    @app.delete(f"{API_PREFIX}/queue/{{item_id}}", response_model=list[models.QueueItem])
    async def queue_remove(item_id: str) -> list[models.QueueItem]:
        item = next((i for i in app.state.queue if i["id"] == item_id), None)
        if item is None:
            raise HTTPException(status_code=404, detail=f"queue item {item_id} not found")
        if item["status"] == "running":
            raise HTTPException(status_code=409, detail="this item is running; cancel its run instead")
        app.state.queue.remove(item)
        log.info(
            "Run: queue removed id='%s' account='%s' season='%s' workflow='%s'",
            item["id"],
            item["account"],
            item["season"],
            item["workflow"],
        )
        key = (item["account"], item["season"])
        if not _queue_holds(key):
            app.state.in_flight.discard(key)
        return [_queue_item(item) for item in app.state.queue]

    @app.post(f"{API_PREFIX}/queue/run", response_model=list[models.QueueItem])
    async def queue_run(request: Request) -> list[models.QueueItem]:
        _queue_start(request, "")
        return [_queue_item(item) for item in app.state.queue]

    @app.post(f"{API_PREFIX}/queue/{{item_id}}/run", response_model=list[models.QueueItem])
    async def queue_run_one(request: Request, item_id: str) -> list[models.QueueItem]:
        if not any(i["id"] == item_id and i["status"] == "pending" for i in app.state.queue):
            raise HTTPException(status_code=404, detail=f"pending queue item {item_id} not found")
        _queue_start(request, item_id)
        return [_queue_item(item) for item in app.state.queue]

    @app.get(f"{API_PREFIX}/runs/{{run_id}}", response_model=models.RunStatus)
    async def get_run(run_id: str) -> models.RunStatus:
        for run in registry.runs.values():
            if run.id == run_id:
                return registry.with_progress(run)
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")

    @app.post(f"{API_PREFIX}/runs/{{run_id}}/cancel", response_model=models.RunStatus)
    async def cancel_run(run_id: str) -> models.RunStatus:
        """Stop a queued/running run at its next checkpoint.

        The in-flight provider call is not killable mid-request; it finishes
        and its result is discarded, but no new steps are submitted afterwards.
        """
        if not registry.cancel(run_id):
            run = registry.runs.get(run_id)
            if run is None:
                raise HTTPException(status_code=404, detail=f"run {run_id} not found")
            # already terminal: cancellation is a no-op, report the final state
            return run
        return registry.with_progress(registry.runs[run_id])

    @app.get(f"{API_PREFIX}/runs/{{run_id}}/log")
    async def get_run_log(run_id: str) -> dict[str, Any]:
        """Per-run captured log (PLAN-UI phase 7): tail of <root>/runs/<id>.log."""
        run = registry.runs.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} not found")
        path = registry.root / RUN_LOG_DIR / f"{run_id}.log"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="no log captured for this run")
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > RUN_LOG_TAIL_BYTES:
                handle.seek(-RUN_LOG_TAIL_BYTES, 2)
                handle.readline()  # drop the partial first line after a mid-line seek
            text = handle.read().decode("utf-8", "replace")
        return {
            "id": run_id,
            "status": run.status,
            "truncated": size > RUN_LOG_TAIL_BYTES,
            "text": text,
        }

    @app.get(f"{API_PREFIX}/runs/{{run_id}}/events")
    async def run_events(run_id: str) -> StreamingResponse:
        """SSE run updates (PLAN-UI phase 7): status pushes until terminal.

        The stream samples the registry every second - events derive from
        registry state, so the server stays stateless and restart-tolerant.
        """
        if registry.runs.get(run_id) is None:
            raise HTTPException(status_code=404, detail=f"run {run_id} not found")

        async def stream() -> Any:
            for _ in range(1440):  # hard cap: ~24 min of a single run
                run = registry.runs.get(run_id)
                if run is None:
                    break
                # carry the latest reported progress into the SSE payload
                payload = json.dumps(registry.with_progress(run).model_dump())
                yield f"data: {payload}\n\n"
                if run.status in ("succeeded", "failed", "lost"):
                    break
                await asyncio.sleep(1)

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/prompts/{{episode}}")
    async def get_prompt(account: str, season: str, episode: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["prompt"], f"{season}-{episode}.txt")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="prompt file not found")
        return FileResponse(path, media_type="text/plain")

    @app.put(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/prompts/{{episode}}",
        response_model=models.MessageResponse,
    )
    async def put_prompt(account: str, season: str, episode: str, request: Request) -> models.MessageResponse:
        dirs = _season_dirs(request, account, season)
        try:
            episode_id = config.validate_episode(episode)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        path = _safe_child(dirs["prompt"], f"{season}-{episode_id}.txt")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="prompt file not found; run prompts first")
        try:
            text = (await request.body()).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"body is not valid UTF-8: {exc}") from exc
        await asyncio.to_thread(path.write_text, text, "utf-8")
        return models.MessageResponse(message=f"saved prompt {account}/{season}/{episode_id}")

    @app.delete(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/prompts/{{episode}}",
        response_model=models.MessageResponse,
    )
    async def delete_prompt(account: str, season: str, episode: str, request: Request) -> models.MessageResponse:
        """Remove an episode's prompt (plus its caption and sha sidecar); a
        later prompts run re-creates the prompt from the guide."""
        dirs = _season_dirs(request, account, season)
        try:
            episode_id = config.validate_episode(episode)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        prompt_path = _safe_child(dirs["prompt"], f"{season}-{episode_id}.txt")
        caption_path = _safe_child(dirs["prompt"], f"{season}-{episode_id}.caption.txt")
        if not prompt_path.is_file() and not caption_path.is_file():
            raise HTTPException(status_code=404, detail="prompt not found")
        prompt_path.unlink(missing_ok=True)
        caption_path.unlink(missing_ok=True)
        _safe_child(dirs["prompt"], f"{season}-{episode_id}.caption.sha").unlink(missing_ok=True)
        return models.MessageResponse(message=f"deleted prompt artifacts for {episode_id}")

    @app.put(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/guides",
        response_model=models.MessageResponse,
    )
    async def put_season_guide(account: str, season: str, request: Request) -> models.MessageResponse:
        """Save a hand-edited season bible (validated; guides --force overwrites)."""
        from app import prompts as prompts_module

        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["prompt"], f"{season}-summary.json")
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=f"body is not valid JSON: {exc}") from exc
        try:
            prompts_module.validate_season_summary(data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await asyncio.to_thread(config.save_json, path, data)
        return models.MessageResponse(message=f"saved season bible {account}/{season}")

    @app.put(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/guides/{{episode}}",
        response_model=models.MessageResponse,
    )
    async def put_episode_guide(account: str, season: str, episode: str, request: Request) -> models.MessageResponse:
        """Save a hand-edited episode guideline (validated; guides --force overwrites)."""
        from app import prompts as prompts_module

        dirs = _season_dirs(request, account, season)
        try:
            episode_id = config.validate_episode(episode)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        path = _safe_child(dirs["prompt"], f"{season}-{episode_id}-summary.json")
        try:
            data = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail=f"body is not valid JSON: {exc}") from exc
        try:
            prompts_module.validate_episode_summary(data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await asyncio.to_thread(config.save_json, path, data)
        return models.MessageResponse(message=f"saved guideline {account}/{season}/{episode_id}")

    @app.put(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/captions/{{episode}}",
        response_model=models.MessageResponse,
    )
    async def put_caption(account: str, season: str, episode: str, request: Request) -> models.MessageResponse:
        dirs = _season_dirs(request, account, season)
        try:
            episode_id = config.validate_episode(episode)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        path = _safe_child(dirs["prompt"], f"{season}-{episode_id}.caption.txt")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="caption file not found; run caption first")
        try:
            text = (await request.body()).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"body is not valid UTF-8: {exc}") from exc
        await asyncio.to_thread(path.write_text, text, "utf-8")
        return models.MessageResponse(message=f"saved caption {account}/{season}/{episode_id}")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/requests/{{episode}}")
    async def get_request(account: str, season: str, episode: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["video"], f"{season}-{episode}.request.json")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="wire request not captured yet")
        return FileResponse(path, media_type="application/json")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/responses/{{episode}}")
    async def get_response(account: str, season: str, episode: str, request: Request) -> FileResponse:
        """Captured provider response (request id, status, raw payload) for an episode."""
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["video"], f"{season}-{episode}.response.json")
        if not path.is_file():
            # entries recorded before wire capture: reconstruct from the manifest
            await asyncio.to_thread(video_tools.backfill_wire_responses, dirs, season)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="wire response not captured yet")
        return FileResponse(path, media_type="application/json")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/captions/{{episode}}")
    async def get_caption(account: str, season: str, episode: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["prompt"], f"{season}-{episode}.caption.txt")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="caption file not found")
        return FileResponse(path, media_type="text/plain")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/videos")
    async def list_videos(account: str, season: str, request: Request) -> list[dict[str, Any]]:
        dirs = _season_dirs(request, account, season)
        rows = [{"name": p.name, "size": p.stat().st_size, "modified": p.stat().st_mtime, "where": "final"} for p in sorted(dirs["video"].glob("*.mp4"))]
        listed = {row["name"] for row in rows}
        raw_dir = dirs.get("raw")
        if raw_dir is not None and raw_dir.is_dir():
            # not-yet-finalized renders are listable too (same names as the
            # delivered files they will become)
            rows += [{"name": p.name, "size": p.stat().st_size, "modified": p.stat().st_mtime, "where": "raw"} for p in sorted(raw_dir.glob("*.mp4")) if p.name not in listed]
        return rows

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/videos/{{name}}")
    async def get_video(account: str, season: str, name: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _video_path(dirs, name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="video not found")
        return FileResponse(path, media_type="video/mp4")

    @app.delete(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/videos/{{name}}")
    async def delete_video(account: str, season: str, name: str, request: Request) -> models.MessageResponse:
        """Remove a video file (plus its raw render); the claiming manifest
        entry resets to ungenerated so a later video run re-renders it."""
        dirs = _season_dirs(request, account, season)
        raw_dir = dirs["video"] / video_tools.RAW_DIR
        path = _safe_child(dirs["video"], name)
        if not path.is_file() and not (raw_dir / name).is_file():
            raise HTTPException(status_code=404, detail="video not found")
        if path.is_file():
            path.unlink()
        (raw_dir / name).unlink(missing_ok=True)
        # the provider backup + dlss/watermark sidecars and the premark backup
        # belong to the same render: drop them too so a later re-render starts
        # from a clean slate
        (raw_dir / (name + dlss_tools.PROVIDER_SUFFIX)).unlink(missing_ok=True)
        (raw_dir / (name + dlss_tools.SIDECAR_SUFFIX)).unlink(missing_ok=True)
        (raw_dir / (name + watermark_tools.SIDECAR_SUFFIX)).unlink(missing_ok=True)
        (raw_dir / (name + watermark_tools.PREMARK_SUFFIX)).unlink(missing_ok=True)
        manifest = await asyncio.to_thread(video_tools.load_manifest, dirs)
        changed = False
        for entry in manifest.entries.values():
            if entry.file == name:
                entry.status = "pending"
                entry.file = ""
                entry.compress = "pending"
                entry.compress_error = ""
                changed = True
        if changed:
            await asyncio.to_thread(video_tools.save_manifest, dirs, manifest)
        return models.MessageResponse(message=f"deleted {name}")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/videos/{{name}}/info")
    async def get_video_info(account: str, season: str, name: str, request: Request) -> dict[str, Any]:
        """Technical facts about a video file: resolution, codecs, duration, bitrate."""
        dirs = _season_dirs(request, account, season)
        path = _video_path(dirs, name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="video not found")
        try:
            return await asyncio.to_thread(ffmpeg_tools.probe_video_info, path)
        except ffmpeg_tools.FfmpegError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/image/{{kind}}/{{name}}")
    async def get_image(account: str, season: str, kind: str, name: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        base = dirs["image_analysis"] if kind == "analysis" else dirs["image"]
        path = _safe_child(base, name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="image not found")
        return FileResponse(path)

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/audio/{{name}}")
    async def get_audio(account: str, season: str, name: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["audio"], name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="audio file not found")
        return FileResponse(path)

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/song/info")
    async def get_song_info(account: str, season: str, request: Request) -> dict[str, Any]:
        """Technical facts about the season song: codec, bitrate, channels, etc.

        Probed live (ffprobe is fast and metadata is immutable per file), so a
        swapped-in song never shows stale info.
        """
        dirs = _season_dirs(request, account, season)
        try:
            cfg = config.load_season_config(_root(request), account, season)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        path = _safe_child(dirs["audio"], cfg.song_file)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="song file not found")
        try:
            info = await asyncio.to_thread(ffmpeg_tools.probe_info, path)
            info["tags"] = await asyncio.to_thread(ffmpeg_tools.probe_tags, path)
        except ffmpeg_tools.FfmpegError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return info

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/song/artwork")
    async def get_song_artwork(account: str, season: str, request: Request) -> FileResponse:
        """Embedded cover image of the song (404 when it carries none).

        Cached under audio/analysis keyed by song mtime; re-extracted when the
        song file is replaced.
        """
        dirs = _season_dirs(request, account, season)
        try:
            cfg = config.load_season_config(_root(request), account, season)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        song = _safe_child(dirs["audio"], cfg.song_file)
        if not song.is_file():
            raise HTTPException(status_code=404, detail="song file not found")
        cache = dirs["analysis"] / f".artwork-{int(song.stat().st_mtime)}.jpg"
        if not cache.is_file():
            # extract_artwork always writes a .jpg at the given path (no subdir)
            ok = await asyncio.to_thread(ffmpeg_tools.extract_artwork, song, cache)
            if not ok:
                raise HTTPException(status_code=404, detail="no embedded artwork")
        if not cache.is_file():
            # the cache vanished between extraction and serving (concurrent
            # copy/move pruned it): report it like a missing artwork instead of
            # letting FileResponse blow up with a 500
            raise HTTPException(status_code=404, detail="artwork cache vanished")
        return FileResponse(cache, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/artifacts")
    async def list_artifacts(account: str, season: str, request: Request) -> list[dict[str, Any]]:
        """Season artifact files (PLAN-UI phase 4): every file of the season
        except in-flight .part downloads, so the artifacts tab summary
        reflects real on-disk sizes; the UI only previews known types."""
        dirs = _season_dirs(request, account, season)
        base = dirs["base"]
        out: list[dict[str, Any]] = []
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.name.endswith(".part"):
                continue
            out.append({"path": str(path.relative_to(base)), "size": path.stat().st_size})
        return out

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/artifact")
    async def get_artifact(account: str, season: str, path: str, request: Request) -> FileResponse:
        """Serve one artifact file by season-relative path, traversal-guarded."""
        dirs = _season_dirs(request, account, season)
        target = _safe_child(dirs["base"], path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail="artifact not found")
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        # artifacts change when workflows re-run; browsers must not serve a
        # stale cached copy (insights/loudness/manifest refresh in the UI)
        return FileResponse(target, media_type=media_type, headers={"Cache-Control": "no-store"})

    dist = Path(__file__).resolve().parent.parent / "web" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="web")  # production single-process
    return app


def build_web(dist: Path) -> bool:
    """Rebuild web/dist so `serve` never hands out a stale client bundle.

    Returns True when the rebuild ran successfully; False when npm is missing
    or the build fails and the existing dist is served as-is.
    """
    if not shutil.which("npm"):
        log.warning("Server: npm not found; serving existing web build")
        return False
    log.info("Server: rebuilding web client")
    started = time.monotonic()
    code = subprocess.run(
        ["npm", "run", "build"],
        cwd=dist.parent,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    ).returncode
    timing.mark("web-build", time.monotonic() - started)
    if code != 0:
        log.warning("Server: web build failed exit=%s; serving existing web build", code)
        return False
    return True


# uvicorn ships sentence-style records ("Started server process [pid]",
# "Uvicorn running on ... (Press CTRL+C to quit)"); rewrite them into the
# repo's `Server: key=value` format so every line in the log matches.
class UvicornFilter(logging.Filter):
    """Rewrite uvicorn/starlette records to `Server: key=value ...` form."""

    # ordered (fullmatch-style) rewrites: first match wins
    _REWRITES: ClassVar[list[tuple[re.Pattern[str], str]]] = [
        (re.compile(r"^Started reloader process \[(\d+)\]$"), r"Server: reloader started pid=\1"),
        (re.compile(r"^Started server process \[(\d+)\]$"), r"Server: started pid=\1"),
        (re.compile(r"^Finished server process \[(\d+)\]$"), r"Server: finished pid=\1"),
        (re.compile(r"^Uvicorn running on (?P<url>\S+) \(Press CTRL\+C to quit\)$"), r"Server: running url='\g<url>'"),
        (re.compile(r"^Waiting for application startup\.$"), r"Server: waiting for application startup"),
        (re.compile(r"^Application startup complete\.$"), r"Server: application startup complete"),
        (re.compile(r"^Waiting for application shutdown\.$"), r"Server: waiting for application shutdown"),
        (re.compile(r"^Application shutdown complete\.$"), r"Server: application shutdown complete"),
        (re.compile(r"^Shutting down[,.]?.*$"), r"Server: shutting down"),
        (
            re.compile(r'^(?P<client>\S+) - "(?P<method>[A-Z]+) (?P<target>\S+) HTTP/[^"]*" (?P<status>\d+)$'),
            r"Server: access client='\g<client>' method='\g<method>' path='\g<target>' status=\g<status>",
        ),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if not isinstance(text, str):
            return True
        for pattern, replacement in UvicornFilter._REWRITES:
            mapped = pattern.sub(replacement, text, count=1)
            if mapped != text:
                record.msg = mapped
                record.args = ()
                return True
        # unrecognized uvicorn line: keep the text but stamp the ACTION tag so
        # nothing escapes the `Server:` family in the log
        if not re.match(r"^[A-Z][A-Za-z0-9]*:\s", text):
            record.msg = f"Server: {text}"
            record.args = ()
        return True


def _install_access_log() -> None:
    """Route uvicorn/Starlette server logs through the app's rich log so the
    console shows one format. Uvicorn's own logs come from dedicated child
    loggers (uvicorn.error / uvicorn.access); logging.basicConfig set the root
    handler to NullHandler, but uvicorn.run applies its own default LOGGING_CONFIG
    on top, so repoint these loggers at the socials logger afterwards."""

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True  # records reach socials' handlers via the root logger
        logger.addFilter(UvicornFilter())  # sentence style -> Server: key=value
        # uvicorn.access INFO logs every HTTP request; warnings/errors only.
        # uvicorn.error/info stay at INFO so the startup banner ("Uvicorn
        # running on ...", "Application startup complete") is visible -
        # otherwise serve looks hung after the web-build line.
        logger.setLevel(logging.WARNING if name == "uvicorn.access" else logging.INFO)

    # root starts as ERROR + NullHandler (logger.init sets basicConfig) — give it
    # the socials handlers so propagated uvicorn records render in app format
    # and land in the log file / ring buffer like everything else
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    for handler in list(log.handlers):
        root.addHandler(handler)

    # socials records would otherwise emit twice: once through their own
    # handlers and again via propagation to the root handlers added above
    logging.getLogger("socials").propagate = False

    # httpx/httpcore2 log every wire event at DEBUG (connect_tcp.started,
    # headers, bodies...); their summary lines are enough. httpcore2 splits
    # into per-module loggers (httpcore2.connection, etc.). numba (pulled in
    # by librosa for the madmom analysis) traces every JIT'd function through
    # numba.core.byteflow/interpreter at DEBUG — an entire bytecode dump per
    # call, which flooded socials.log during madmom runs. huggingface_hub
    # asset fetches (demucs/qwen3 checkpoints in the asr workflow) log every
    # HTTPS request through urllib3.connectionpool and every cache lock
    # through filelock; one line per download is plenty. openai gets WARNING:
    # the UI probes /api/v1/health regularly, so at INFO its "HTTP Request:
    # GET /v1/models ... 200 OK" line lands in socials.log on every ping, and
    # the SDK's private _base_client/_client loggers emit two more wire-debug
    # lines per call ("HTTP Response: GET 200", "request_id: None") - those
    # inherit root DEBUG unless clamped on the openai logger itself.
    for noisy in (
        "httpcore",
        "httpcore2",
        "asyncio",
        "numba",
        "urllib3",
        "filelock",
        "huggingface_hub",
        # Pillow logs "Importing <X>ImagePlugin" + an EXIF tag line per decode
        # at DEBUG; the homepage tint pass opens a character image on every
        # /projects list, which flooded socials.log with plugin/EXIF chatter.
        # Pinning the parent covers every PIL.<plugin> child logger.
        "PIL",
    ):
        logging.getLogger(noisy).setLevel(logging.INFO)
    # the openai SDK ships a forked httpx under its own "httpx2" logger name;
    # "httpx" above does not match it, so its per-request "HTTP Request: GET
    # ... 200 OK" INFO line lands in socials.log on every /health ping
    # the openai SDK ships a forked httpx under its own "httpx2" logger name;
    # "httpx" does not match it, so both forks are pinned to WARNING: at INFO
    # their per-request "HTTP Request: GET ... 200 OK" line floods socials.log
    # (the tela serve daemon health-poll alone fires twice a second). Workflows
    # log their own meaningful lines, so the wire summaries add nothing.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)

    # clamp the openai private loggers too: a child logger with its own level
    # wins over the parent, and these carry the per-request wire debug
    for private in (
        "openai._base_client",
        "openai._client",
        "openai._response",
        "openai._legacy_response",
        "openai._retry",
    ):
        logging.getLogger(private).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(prog="socials serve", description="Run the REST API server")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--no-build",
        action="store_true",
        help="skip the web client rebuild (serve existing web/dist)",
    )
    parser.add_argument("--reload", action="store_true", help="auto-reload on code changes (dev)")
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="show underscore-prefixed projects in the UI",
    )
    args = parser.parse_args(argv)
    ffmpeg_tools.ensure_available()
    if not args.no_build:
        build_web(Path(__file__).resolve().parent.parent / "web" / "dist")
    app = create_app(Path(args.project_root), show_hidden=args.all)
    _install_access_log()
    # log_config=None makes uvicorn skip its default LOGGING_CONFIG, which
    # would otherwise re-add its own plain-format handlers on top of ours.
    # Ctrl+c: uvicorn shuts down gracefully (its "Finished server process"
    # line prints), THEN re-raises SIGINT to restore the default behaviour -
    # without this catch, rich's excepthook renders that KeyboardInterrupt +
    # the chained lifespan CancelledError as a full traceback on a clean exit.
    with contextlib.suppress(KeyboardInterrupt):
        uvicorn.run(app, host=args.host, port=args.port, reload=args.reload, log_config=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
