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
import os
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import api_models as models
from app import config
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app.config import ConfigError, season_dirs
from app.logger import log

API_PREFIX = "/api/v1"
RUNS_FILE = "runs.json"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


class RunRegistry:
    """In-memory run tracking mirrored to <root>/runs.json (PLAN-5 step 3)."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs: dict[str, models.RunStatus] = {}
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
        config.save_json(
            self.root / RUNS_FILE, {"runs": [r.model_dump() for r in self.runs.values()]}
        )

    def create(self, workflow: str, account: str, season: str) -> models.RunStatus:
        run = models.RunStatus(
            id=uuid4().hex[:12],
            workflow=workflow,
            account=account,
            season=season,
            status="queued",
            started_at=_now(),
        )
        self.runs[run.id] = run
        self._save()
        return run

    def update(self, run_id: str, status: str, error: str = "") -> None:
        run = self.runs.get(run_id)
        if run is None:
            return
        run.status = status
        run.error = error
        if status in ("succeeded", "failed", "lost"):
            run.finished_at = _now()
        self._save()

    def list_for(
        self, account: str | None = None, season: str | None = None
    ) -> list[models.RunStatus]:
        runs = [
            run
            for run in self.runs.values()
            if (account is None or run.account == account)
            and (season is None or run.season == season)
        ]
        return sorted(runs, key=lambda r: r.started_at, reverse=True)


_registry: RunRegistry | None = None


def _root(request: Request) -> Path:
    return Path(request.app.state.project_root)


def _run_workflow(
    registry: RunRegistry, request: Request, run: models.RunStatus, body: models.RunRequest
) -> None:
    root = _root(request)
    try:
        code = _invoke(body.workflow, root, run.account, run.season, body)
        registry.update(
            run.id, "succeeded" if code == 0 else "failed", "" if code == 0 else f"exit code {code}"
        )
    except Exception as exc:  # workflow errors surface through the run record
        log.warning("run %s failed: %s", run.id, exc)
        registry.update(run.id, "failed", str(exc))


def _invoke(workflow: str, root: Path, account: str, season: str, body: models.RunRequest) -> int:
    if workflow == "audio":
        from app import analyze

        return analyze.analyze(root, account, season, body.force)
    if workflow == "asr":
        from app import asr

        args = argparse.Namespace(
            project_root=str(root),
            account=account,
            season=season,
            genre="",
            align=body.align,
            device=body.device,
            compile=False,
            force=body.force,
        )
        return asr.run_asr(args)
    if workflow == "image":
        from app import analyze_image

        return analyze_image.analyze_image(root, account, season, body.force)
    if workflow == "prompts":
        from app import prompts

        return prompts.prompts(root, account, season, body.force, dry_run=False)
    if workflow == "caption":
        from app import caption

        return caption.captions(root, account, season, body.force)
    if workflow == "video":
        from app import video

        return video.video(
            root, account, season, body.force, body.preview, body.episodes, body.no_compress
        )
    msg = f"unknown workflow {workflow!r}"
    raise ConfigError(msg)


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
        return models.HealthResponse(llm_reachable=bool(llm_ok))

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

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons")
    async def list_seasons(account: str) -> list[str]:
        base = Path(app.state.project_root) / account
        if not (base / "config.json").is_file():
            raise HTTPException(status_code=404, detail=f"account not found: {account}")
        return sorted(p.parent.name for p in base.glob("s*/config.json"))

    @app.post(f"{API_PREFIX}/projects/{{account}}/init", response_model=models.MessageResponse)
    async def init_season(account: str, body: models.InitRequest) -> models.MessageResponse:
        from app import init as init_module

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
            str(body.episodes),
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
        if body.theme:
            argv += ["--theme", body.theme]
        try:
            code = init_module.main(argv)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if code != 0:
            raise HTTPException(status_code=400, detail="init failed (see server log)")
        return models.MessageResponse(message=f"initialized {account}/{body.season}")

    @app.get(
        f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/status",
        response_model=models.SeasonStatus,
    )
    async def season_status(account: str, season: str, request: Request) -> models.SeasonStatus:
        dirs = _season_dirs(request, account, season)
        episodes_path = dirs["analysis"] / "episodes.json"
        episodes: list[models.EpisodeStatus] = []
        manifest_entries: dict[str, Any] = {}
        manifest_file = dirs["video"] / "manifest.json"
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
        videos = [
            {"name": p.name, "size": p.stat().st_size} for p in sorted(dirs["video"].glob("*.mp4"))
        ]
        image_analysis = {
            "character": (dirs["image_analysis"] / "character.json").is_file(),
            "style": (dirs["image_analysis"] / "style.json").is_file(),
        }
        return models.SeasonStatus(
            account=account,
            season=season,
            config_exists=config_exists,
            analysis_exists=episodes_path.is_file(),
            episodes=episodes,
            image_analysis=image_analysis,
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

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/prompts/{{episode}}")
    async def get_prompt(account: str, season: str, episode: str, request: Request) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["prompt"], f"{season}-{episode}.txt")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="prompt file not found")
        return FileResponse(path, media_type="text/plain")

    @app.get(f"{API_PREFIX}/projects/{{account}}/seasons/{{season}}/requests/{{episode}}")
    async def get_request(
        account: str, season: str, episode: str, request: Request
    ) -> FileResponse:
        dirs = _season_dirs(request, account, season)
        path = _safe_child(dirs["video"], f"{season}-{episode}.request.json")
        if not path.is_file():
            raise HTTPException(status_code=404, detail="wire request not captured yet")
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

    dist = Path(__file__).resolve().parent.parent / "web" / "dist"
    if dist.is_dir():
        app.mount(
            "/", StaticFiles(directory=str(dist), html=True), name="web"
        )  # production single-process
    return app


def main(argv: list[str] | None = None) -> int:
    import uvicorn

    parser = argparse.ArgumentParser(prog="socials serve", description="Run the REST API server")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="auto-reload on code changes (dev)")
    args = parser.parse_args(argv)
    ffmpeg_tools.ensure_available()
    app = create_app(Path(args.project_root))
    uvicorn.run(app, host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
