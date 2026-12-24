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
import json
import logging
import mimetypes
import os
import shutil
import subprocess
import threading
import time
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile

from app import api_models as models
from app import config, timing
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app import video as video_tools
from app.config import ConfigError, season_dirs
from app.logger import log

API_PREFIX = "/api/v1"
RUNS_FILE = "runs.json"
# upload limits (PLAN-UI phase 2): 200MB cap, streamed to disk
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
UPLOAD_CHUNK = 1024 * 1024
AUDIO_SUFFIXES = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".opus", ".webm"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
# viewer-friendly artifact types (PLAN-UI phase 4)
ARTIFACT_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".json", ".txt", ".mp3", ".wav", ".log"}
# per-run log capture (PLAN-UI phase 7): server-side tail per finished run
RUN_LOG_DIR = "runs"
RUN_LOG_TAIL_BYTES = 256 * 1024
# season copy (PLAN-UI phase 7): season_dirs keys always copied alongside
# config.json (image_analysis nests inside image, so image covers both;
# audio/analysis is covered by the audio flag when it is set)
_COPY_ALWAYS_DIRS = ("prompt", "image")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


class RunRegistry:
    """In-memory run tracking mirrored to <root>/runs.json (PLAN-5 step 3)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs: dict[str, models.RunStatus] = {}
        # runs are mutated from the event-loop thread (create) AND from
        # asyncio.to_thread workers (update); one lock keeps dict iteration
        # and concurrent runs.json saves from racing each other
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        path = self.root / RUNS_FILE
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("%s: unreadable (%s); starting empty", RUNS_FILE, exc)
            return
        if not isinstance(data, dict):  # valid JSON, wrong shape: degrade, don't crash startup
            log.warning("%s: not a JSON object; starting empty", RUNS_FILE)
            return
        for item in data.get("runs", []):
            try:
                run = models.RunStatus(**item)
            except (TypeError, ValueError) as exc:  # malformed record: drop, don't block startup
                log.warning("%s: skipping malformed run record (%s)", RUNS_FILE, exc)
                continue
            if run.status in ("running", "queued"):
                run.status = "lost"  # in-flight at restart; re-trigger to resume
                run.error = run.error or "server restarted while run was in flight"
            self.runs[run.id] = run
        self._save()

    def _save(self) -> None:
        """Persist the registry; the caller must hold self._lock."""
        config.save_json(
            self.root / RUNS_FILE, {"runs": [r.model_dump() for r in self.runs.values()]}
        )

    def snapshot(self) -> list[models.RunStatus]:
        """A stable copy of all runs (safe to iterate without the lock)."""
        with self._lock:
            return list(self.runs.values())

    def create(self, workflow: str, account: str, season: str) -> models.RunStatus:
        run = models.RunStatus(
            id=uuid4().hex[:12],
            workflow=workflow,
            account=account,
            season=season,
            status="queued",
            started_at=_now(),
        )
        with self._lock:
            self.runs[run.id] = run
            self._save()
        return run

    def update(self, run_id: str, status: str, error: str = "") -> None:
        with self._lock:
            run = self.runs.get(run_id)
            if run is None:
                return
            run.status = status
            run.error = error
            if status in ("succeeded", "failed", "lost"):
                run.finished_at = _now()
            run.log_exists = (self.root / RUN_LOG_DIR / f"{run_id}.log").is_file()
            self._save()

    def list_for(
        self, account: str | None = None, season: str | None = None
    ) -> list[models.RunStatus]:
        with self._lock:
            runs = [
                run
                for run in self.runs.values()
                if (account is None or run.account == account)
                and (season is None or run.season == season)
            ]
        return sorted(runs, key=lambda r: r.started_at, reverse=True)


def _root(request: Request) -> Path:
    return Path(request.app.state.project_root)


def _run_workflow(
    registry: RunRegistry, request: Request, run: models.RunStatus, body: models.RunRequest
) -> None:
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
    try:
        try:
            code = _invoke(body.workflow, root, run.account, run.season, body)
            registry.update(
                run.id,
                "succeeded" if code == 0 else "failed",
                "" if code == 0 else f"exit code {code}",
            )
        # workflow errors surface through the run record
        # pylint: disable-next=broad-exception-caught
        except Exception as exc:
            log.warning("run %s failed: %s", run.id, exc)
            registry.update(run.id, "failed", str(exc))
    finally:
        log.removeHandler(handler)
        handler.close()
        worker.name = original_name


def _invoke(workflow: str, root: Path, account: str, season: str, body: models.RunRequest) -> int:
    if workflow == "madmom":
        from app import madmom

        return madmom.madmom(root, account, season, body.force)
    if workflow == "audio":
        from app import analyze

        return analyze.analyze(root, account, season, body.force)
    if workflow == "asr":
        from app import asr

        # device comes from the main project settings (config.json / env); a
        # per-run value can still pin it when explicitly set
        try:
            main_device = config.load_project_config(root).asr_device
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
            text_share=body.text_share,
        )
    if workflow == "caption":
        from app import caption

        return caption.captions(
            root, account, season, body.force, caption.normalize_tags(body.tags)
        )
    if workflow == "video":
        return video_tools.video(
            root,
            account,
            season,
            body.force,
            body.preview,
            body.episodes,
            body.no_compress,
            ref_audio=body.ref_audio,
            ref_vocals=body.ref_vocals,
        )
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
                    msg = (
                        f"upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)}MB limit: "
                        f"{upload.filename}"
                    )
                    raise HTTPException(status_code=413, detail=msg)
                handle.write(chunk)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
        await upload.close()
    return size


def _season_dirs(request: Request, account: str, season: str) -> dict[str, Path]:
    root = _root(request)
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


def _optional_json(path: Path) -> dict[str, Any]:
    """Best-effort JSON dict load; corrupt/unreadable files degrade to {}."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("%s: unreadable (%s); treating as empty", path.name, exc)
        return {}
    return data if isinstance(data, dict) else {}


def create_app(project_root: Path) -> FastAPI:
    app = FastAPI(title="socials", version="1.0.0")
    app.state.project_root = str(project_root)
    registry = RunRegistry(project_root)
    app.state.registry = registry
    app.state.run_locks = {}
    app.state.in_flight = set()
    api_key = os.environ.get("SOCIALS_API_KEY", "")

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

    @app.get(f"{API_PREFIX}/health", response_model=models.HealthResponse)
    async def health() -> models.HealthResponse:
        llm_ok = False
        try:
            project = config.load_project_config(Path(app.state.project_root))
            llm_ok = await asyncio.to_thread(llm_tools.ping, project.llm)
        except (ConfigError, OSError):
            pass
        return models.HealthResponse(llm_reachable=llm_ok)

    @app.get(f"{API_PREFIX}/projects")
    async def list_projects() -> list[dict[str, Any]]:
        projects = []
        for entry in sorted(Path(app.state.project_root).glob("*/config.json")):
            projects.append({"account": entry.parent.name, "path": str(entry.parent)})
        return projects

    @app.post(f"{API_PREFIX}/projects", response_model=models.MessageResponse)
    async def list_or_create(body: dict[str, Any]) -> models.MessageResponse:
        del body
        return models.MessageResponse(message="use POST /projects/{account}/init to create seasons")

    @app.get(f"{API_PREFIX}/projects/{{account}}/character")
    async def get_character(account: str) -> FileResponse:
        """Account-level character image: newest `char-*` image across seasons.

        Used for account-card thumbnails; 404 when the account has none yet.
        """
        base = Path(app.state.project_root) / account
        if not (base / "config.json").is_file():
            raise HTTPException(status_code=404, detail=f"account not found: {account}")
        root = Path(app.state.project_root)

        def _mtime(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except OSError:  # deleted between glob and stat: sort it last
                return 0.0

        for season_dir in sorted(base.glob("s*/"), reverse=True):
            image_dir = season_dirs(root, account, season_dir.name)["image"]
            # images only: ARTIFACT_SUFFIXES also covers .json/.txt, and a
            # stray char-notes.txt must not be served as the character image
            candidates = sorted(
                (p for p in image_dir.glob("char-*") if p.suffix.lower() in IMAGE_SUFFIXES),
                key=_mtime,
                reverse=True,
            )
            for path in candidates:
                if path.is_file():
                    return FileResponse(path)
        raise HTTPException(status_code=404, detail="no character image for this account")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons")
    async def list_seasons(account: str) -> list[str]:
        base = Path(app.state.project_root) / account
        if not (base / "config.json").is_file():
            raise HTTPException(status_code=404, detail=f"account not found: {account}")
        return sorted(p.parent.name for p in base.glob("s*/config.json"))

    @app.delete(f"{API_PREFIX}/projects/{{account}}", response_model=models.MessageResponse)
    async def delete_project(
        account: str, confirm: str, request: Request
    ) -> models.MessageResponse:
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
            raise HTTPException(
                status_code=409, detail=f"account {account_name} has a run in flight"
            )
        await asyncio.to_thread(shutil.rmtree, base)
        return models.MessageResponse(message=f"deleted account {account_name}")

    @app.delete(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}",
        response_model=models.MessageResponse,
    )
    async def delete_season(
        account: str, season: str, confirm: str, request: Request
    ) -> models.MessageResponse:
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
            raise HTTPException(
                status_code=409, detail=f"season {account}/{season_id} is busy; wait for the run"
            )
        await asyncio.to_thread(shutil.rmtree, dirs["base"])
        return models.MessageResponse(message=f"deleted season {account}/{season_id}")

    @app.post(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/copy",
        response_model=models.MessageResponse,
    )
    async def copy_season(
        account: str, season: str, body: models.SeasonCopyRequest, request: Request
    ) -> models.MessageResponse:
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
            # season ids embed in artifact filenames (s01-e01.txt, acc-s01-song.mp3)
            for key in copy_dirs:
                for path in dirs[key].rglob("*"):
                    if not path.is_file():
                        continue
                    if f"{src}-" in path.name:
                        path.rename(path.with_name(path.name.replace(f"{src}-", f"{target}-")))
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
        manifest and audio-analysis JSON; media files stay out by default.
        """
        dirs = _season_dirs(request, account, season)
        base = dirs["base"]
        include_roots = [base]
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
                        if path.is_file():
                            arc = str(path.relative_to(base))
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
    async def dashboard() -> list[models.AccountSummary]:
        """Aggregate counts across accounts in one call (PLAN-UI phase 7).

        Reads manifests/episodes directly instead of per-season /status fan-out.
        """
        rows: list[models.AccountSummary] = []
        root = Path(app.state.project_root)
        for entry in sorted(root.glob("*/config.json")):
            account_name = entry.parent.name
            summary = models.AccountSummary(account=account_name)
            for season_base in sorted(entry.parent.glob("s*/config.json")):
                summary.seasons += 1
                episodes_path = season_base.parent / "audio" / "analysis" / "episodes.json"
                if episodes_path.is_file():
                    data = _optional_json(episodes_path)
                    summary.episodes_total += len(
                        [e for e in data.get("episodes", []) if isinstance(e, dict)]
                    )
                manifest = _optional_json(season_base.parent / "video" / "manifest.json")
                for value in (manifest.get("entries") or {}).values():
                    if isinstance(value, dict) and value.get("status") == "completed":
                        summary.videos_done += 1
            summary.failed_runs = len(
                [
                    run
                    for run in registry.snapshot()
                    if run.account == account_name and run.status == "failed"
                ]
            )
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

        body.audio = resolve_input(body.audio)
        body.image = resolve_input(body.image)
        if body.style_image:
            body.style_image = resolve_input(body.style_image)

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
            "--provider",
            body.provider,
            "--provider-model",
            body.provider_model,
            "--resolution",
            body.resolution,
            "--aspect-ratio",
            body.aspect_ratio,
        ]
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
        try:
            # off the event loop: init runs ffmpeg work (normalize/probe) that
            # would otherwise stall every other request for seconds
            code = await asyncio.to_thread(init_module.main, argv)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if code != 0:
            raise HTTPException(status_code=400, detail="init failed (see server log)")
        return models.MessageResponse(message=f"initialized {account}/{body.season}")

    @app.post(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/upload",
        response_model=models.UploadListResponse,
    )
    async def upload_files(
        account: str, season: str, request: Request
    ) -> models.UploadListResponse:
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
        items = [
            (key, value)
            for key, value in form.multi_items()
            if isinstance(value, UploadFile) and value.filename
        ]
        if not items:
            raise HTTPException(status_code=400, detail="no files uploaded")
        root = Path(app.state.project_root)
        dirs = season_dirs(root, account_name, season_id)
        dirs["audio"].mkdir(parents=True, exist_ok=True)
        dirs["image"].mkdir(parents=True, exist_ok=True)
        results: list[models.UploadResponse] = []
        for field, upload in items:
            if field not in ("audio", "image", "style_image"):
                msg = f"unknown upload field {field!r}: expected audio, image or style_image"
                raise HTTPException(status_code=400, detail=msg)
            suffix = Path(upload.filename or "").suffix.lower()
            allowed = AUDIO_SUFFIXES if field == "audio" else IMAGE_SUFFIXES
            if suffix not in allowed:
                msg = (
                    f"unsupported extension {suffix!r} for {field}: "
                    f"expected one of {sorted(allowed)}"
                )
                raise HTTPException(status_code=400, detail=msg)
            if field == "audio":
                dst = dirs["audio"] / f"{account_name}-{season_id}-song{suffix}"
            elif field == "image":
                dst = dirs["image"] / f"char{suffix}"
            else:
                dst = dirs["image"] / f"style{suffix}"
            size = await _store_upload(upload, dst)
            results.append(
                models.UploadResponse(field=field, path=str(dst.relative_to(root)), size=size)
            )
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
            "episode_count": cfg.episode_count,
            "episode_duration": cfg.episode_duration,
            "prompt_hints": cfg.prompt_hints,
            "system_instructions": cfg.system_instructions,
            "prompt_instructions": cfg.prompt_instructions,
            "song": cfg.song,
            "song_file": cfg.song_file,
        }

    @app.put(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/config",
        response_model=models.MessageResponse,
    )
    async def put_season_config(
        account: str, season: str, body: models.SeasonConfigRequest, request: Request
    ) -> models.MessageResponse:
        dirs = _season_dirs(request, account, season)
        path = dirs["base"] / "config.json"
        try:
            data = config.load_json(path)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=f"unreadable season config: {exc}") from exc
        updates = body.model_dump()
        try:
            config._validate_season_fields(path, updates)  # pylint: disable=protected-access
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        data.update(updates)
        await asyncio.to_thread(config.save_config, path, data)
        return models.MessageResponse(message=f"updated {account}/{season} config")

    @app.get(f"{API_PREFIX}/settings")
    async def get_settings() -> dict[str, Any]:
        """Project LLM + asr config as stored on disk (env overrides still win)."""
        data = _optional_json(Path(app.state.project_root) / "config.json")
        llm = data.get("llm")
        llm = llm if isinstance(llm, dict) else {}
        return {
            "model": str(llm.get("model", config.DEFAULT_LLM_MODEL)),
            "base_url": str(llm.get("base_url", config.DEFAULT_LLM_BASE_URL)),
            "api_key_env": str(llm.get("api_key_env", config.DEFAULT_LLM_API_KEY_ENV)),
            "asr_device": str(data.get("asr_device", config.DEFAULT_ASR_DEVICE)),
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
        data["llm"] = {
            **(llm if isinstance(llm, dict) else {}),
            "model": body.model,
            "base_url": body.base_url,
        }
        data["asr_device"] = body.asr_device
        await asyncio.to_thread(config.save_config, path, data)
        return models.MessageResponse(
            message="saved settings (env overrides still win): llm + asr device"
        )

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
            manifest_entries = {
                key: value
                for key, value in (data.get("entries") or {}).items()
                if isinstance(value, dict)
            }
        config_exists = (dirs["base"] / "config.json").is_file()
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
                episodes.append(
                    models.EpisodeStatus(
                        id=episode,
                        start=start,
                        end=end,
                        prompt_exists=(dirs["prompt"] / f"{season}-{episode}.txt").is_file(),
                        caption_exists=(
                            dirs["prompt"] / f"{season}-{episode}.caption.txt"
                        ).is_file(),
                        video=manifest_entries.get(episode),
                    )
                )
        caption_files = sorted(dirs["prompt"].glob(f"{season}-e*.caption.txt"))
        prompt_files = [
            p
            for p in sorted(dirs["prompt"].glob(f"{season}-e*.txt"))
            if not p.name.endswith(".caption.txt")
        ]
        manifest_by_file = {}
        for value in manifest_entries.values():
            name = str(value.get("file", "") or "")
            if name:
                manifest_by_file[name] = value
        videos: list[dict[str, Any]] = []
        for p in sorted(dirs["video"].glob("*.mp4")):
            entry = manifest_by_file.get(p.name)
            if entry is not None:
                # the file exists, so it is never "pending": downgrade that to manual
                state = str(entry.get("compress", "") or "done")
                if state == "pending":
                    state = "manual"
                if state == "done" and not video_tools.is_av1(p):
                    state = "manual"  # marked done but not AV1: imported by hand
            elif p.stem.endswith("-full"):
                state = "manual"  # concatenated season file, not per-episode output
            else:
                state = "manual"  # artifact exists but no manifest entry claims it
            videos.append({"name": p.name, "size": p.stat().st_size, "state": state})
        image_analysis = {
            "character": (dirs["image_analysis"] / "character.json").is_file(),
            "style": (dirs["image_analysis"] / "style.json").is_file(),
        }
        images = [
            {"name": p.name, "size": p.stat().st_size}
            for p in sorted(dirs["image"].glob("*"))
            if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and p.is_file()
        ]
        from app import madmom as madmom_module

        asr_exists = any(dirs["asr"].glob("*-lyrics*.json"))
        return models.SeasonStatus(
            account=account,
            season=season,
            config_exists=config_exists,
            analysis_exists=episodes_path.is_file(),
            madmom_exists=(dirs["analysis"] / madmom_module.MADMOM_PATH).is_file(),
            asr_exists=asr_exists,
            episodes=episodes,
            image_analysis=image_analysis,
            images=images,
            captions_exist=bool(caption_files),
            prompts_exist=bool(prompt_files),
            videos=videos,
            runs=registry.list_for(account, season),
        )

    @app.post(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/runs",
        response_model=models.RunStatus,
    )
    async def start_run(
        account: str, season: str, body: models.RunRequest, request: Request
    ) -> models.RunStatus:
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
                in_flight.discard(key)

        asyncio.get_running_loop().create_task(task())
        return run

    @app.get(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/runs",
        response_model=list[models.RunStatus],
    )
    async def list_runs(account: str, season: str) -> list[models.RunStatus]:
        return registry.list_for(account, season)

    @app.get(f"{API_PREFIX}/runs/{{run_id}}", response_model=models.RunStatus)
    async def get_run(run_id: str) -> models.RunStatus:
        for run in registry.runs.values():
            if run.id == run_id:
                return run
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")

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
                payload = json.dumps(run.model_dump())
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
    async def put_prompt(
        account: str, season: str, episode: str, request: Request
    ) -> models.MessageResponse:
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

    @app.put(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/captions/{{episode}}",
        response_model=models.MessageResponse,
    )
    async def put_caption(
        account: str, season: str, episode: str, request: Request
    ) -> models.MessageResponse:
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
    async def get_request(
        account: str, season: str, episode: str, request: Request
    ) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["video"], f"{season}-{episode}.request.json")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="wire request not captured yet")
        return FileResponse(path, media_type="application/json")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/responses/{{episode}}")
    async def get_response(
        account: str, season: str, episode: str, request: Request
    ) -> FileResponse:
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
    async def get_caption(
        account: str, season: str, episode: str, request: Request
    ) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["prompt"], f"{season}-{episode}.caption.txt")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="caption file not found")
        return FileResponse(path, media_type="text/plain")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/videos")
    async def list_videos(account: str, season: str, request: Request) -> list[dict[str, Any]]:
        dirs = _season_dirs(request, account, season)
        return [
            {"name": p.name, "size": p.stat().st_size, "modified": p.stat().st_mtime}
            for p in sorted(dirs["video"].glob("*.mp4"))
        ]

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/videos/{{name}}")
    async def get_video(account: str, season: str, name: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["video"], name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="video not found")
        return FileResponse(path, media_type="video/mp4")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/videos/{{name}}/info")
    async def get_video_info(
        account: str, season: str, name: str, request: Request
    ) -> dict[str, Any]:
        """Technical facts about a video file: resolution, codecs, duration, bitrate."""
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["video"], name)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="video not found")
        return await asyncio.to_thread(ffmpeg_tools.probe_video_info, path)

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/image/{{kind}}/{{name}}")
    async def get_image(
        account: str, season: str, kind: str, name: str, request: Request
    ) -> FileResponse:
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
        info = await asyncio.to_thread(ffmpeg_tools.probe_info, path)
        info["tags"] = await asyncio.to_thread(ffmpeg_tools.probe_tags, path)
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
        """Season artifact files (PLAN-UI phase 4): viewer-friendly types only."""
        dirs = _season_dirs(request, account, season)
        base = dirs["base"]
        out: list[dict[str, Any]] = []
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in ARTIFACT_SUFFIXES:
                continue
            if path.name.endswith(".part"):
                continue
            out.append({"path": str(path.relative_to(base)), "size": path.stat().st_size})
        return out

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/artifact")
    async def get_artifact(account: str, season: str, path: str, request: Request) -> FileResponse:
        """Serve one artifact file by season-relative path, traversal-guarded."""
        dirs = _season_dirs(request, account, season)
        target = _safe_child(dirs["base"], path)
        if not target.is_file() or target.suffix.lower() not in ARTIFACT_SUFFIXES:
            raise HTTPException(status_code=404, detail="artifact not found")
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        # artifacts change when workflows re-run; browsers must not serve a
        # stale cached copy (insights/loudness/manifest refresh in the UI)
        return FileResponse(target, media_type=media_type, headers={"Cache-Control": "no-store"})

    dist = Path(__file__).resolve().parent.parent / "web" / "dist"
    if dist.is_dir():
        app.mount(
            "/", StaticFiles(directory=str(dist), html=True), name="web"
        )  # production single-process
    return app


def build_web(dist: Path) -> bool:
    """Rebuild web/dist so `serve` never hands out a stale client bundle.

    Returns True when the rebuild ran successfully; False when npm is missing
    or the build fails and the existing dist is served as-is.
    """
    if not shutil.which("npm"):
        log.warning("serve: npm not found; serving existing web/dist as-is")
        return False
    log.info("serve: rebuilding web client (npm run build)")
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
        log.warning("serve: web build failed (exit %s); serving existing web/dist as-is", code)
        return False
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
    # into per-module loggers (httpcore2.connection, etc.).
    for noisy in ("httpx", "httpcore", "httpcore2", "openai", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.INFO)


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
    args = parser.parse_args(argv)
    ffmpeg_tools.ensure_available()
    if not args.no_build:
        build_web(Path(__file__).resolve().parent.parent / "web" / "dist")
    app = create_app(Path(args.project_root))
    _install_access_log()
    # log_config=None makes uvicorn skip its default LOGGING_CONFIG, which
    # would otherwise re-add its own plain-format handlers on top of ours
    uvicorn.run(app, host=args.host, port=args.port, reload=args.reload, log_config=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
