"""Run registry for the REST server: in-memory run tracking mirrored to
project/runs.json.

Extracted from app/server.py to keep that module small. Restarts report
in-flight runs as lost (workflows are idempotent, so re-triggering is safe).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from uuid import uuid4

from app import api_models as models
from app import config
from app.logger import log

RUNS_FILE = "runs.json"
# per-run log capture (PLAN-UI phase 7): server-side tail per finished run
RUN_LOG_DIR = "runs"


def now() -> str:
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
        except (ValueError, OSError) as exc:  # JSONDecodeError and UnicodeDecodeError alike
            log.warning("Runs: file='%s' unreadable error='%s'; starting empty", RUNS_FILE, exc)
            return
        if not isinstance(data, dict):  # valid JSON, wrong shape: degrade, don't crash startup
            log.warning("Runs: file='%s' not a JSON object; starting empty", RUNS_FILE)
            return
        records = data.get("runs", [])
        if not isinstance(records, list):
            log.warning("Runs: file='%s' runs is not a list; starting empty", RUNS_FILE)
            return
        for item in records:
            if not isinstance(item, dict):
                log.warning("Runs: file='%s' skipping non-object run record '%s'", RUNS_FILE, item)
                continue
            try:
                run = models.RunStatus(**item)
            except (TypeError, ValueError) as exc:  # malformed record: drop, don't block startup
                log.warning("Runs: file='%s' skipping malformed run record error='%s'", RUNS_FILE, exc)
                continue
            if run.status in ("running", "queued"):
                run.status = "lost"  # in-flight at restart; re-trigger to resume
                run.error = run.error or "server restarted while run was in flight"
            self.runs[run.id] = run
        self._save()

    def _save(self) -> None:
        """Persist the registry; the caller must hold self._lock."""
        config.save_json(self.root / RUNS_FILE, {"runs": [r.model_dump() for r in self.runs.values()]})

    def with_progress(self, run: models.RunStatus) -> models.RunStatus:
        """A copy of *run* carrying its latest reported progress (app/progress.py).

        The registry records themselves stay free of progress fields so the
        persisted runs.json keeps the wire shape; every read path that can
        reach the UI goes through this (single run, list, snapshot, SSE).
        """
        from app import progress as progress_tools

        if run.status not in ("queued", "running"):
            return run
        copy = run.model_copy()
        state = progress_tools.get(run.id)
        if state:
            copy.progress = models.RunProgress(
                done=state.done,
                total=state.total,
                label=state.label,
                detail=state.detail,
                step=state.step,
            )
        return copy

    def snapshot(self) -> list[models.RunStatus]:
        """A stable copy of all runs (safe to iterate without the lock)."""
        with self._lock:
            return [self.with_progress(run) for run in self.runs.values()]

    def create(self, workflow: str, account: str, season: str) -> models.RunStatus:
        run = models.RunStatus(
            id=uuid4().hex[:12],
            workflow=workflow,
            account=account,
            season=season,
            status="queued",
            started_at=now(),
        )
        with self._lock:
            self.runs[run.id] = run
            self._save()
        return run

    def cancel(self, run_id: str) -> bool:
        """Abort an in-flight run at its next checkpoint.

        Records the terminal status immediately so the UI reacts without
        waiting for the worker; the workflow unwinds on the cancellation
        event and its own outcome update is then a no-op.
        """
        with self._lock:
            from app import progress as progress_tools

            run = self.runs.get(run_id)
            if run is None or run.status not in ("queued", "running"):
                return False
            progress_tools.request_cancel(run_id)
            self._terminal(run, "failed", "cancelled by user")
            self._save()
            return True

    def abort_all(self) -> int:
        """Cancel every in-flight run at shutdown; they become *lost*
        (the workflow thread unwinds, and a re-trigger resumes them)."""
        with self._lock:
            from app import progress as progress_tools

            count = 0
            for run_id, run in self.runs.items():
                if run.status in ("queued", "running"):
                    progress_tools.request_cancel(run_id)
                    self._terminal(run, "lost", "server shut down while the run was in flight")
                    count += 1
            if count:
                self._save()
            return count

    def update(self, run_id: str, status: str, error: str = "", note: str = "") -> None:
        with self._lock:
            run = self.runs.get(run_id)
            if run is None:
                return
            # a cancelled or lost run already recorded its terminal reason:
            # the worker unwinding afterwards must not overwrite it (a re-
            # trigger resumes lost runs, so their late outcome is meaningless)
            if run.status == "lost" or (run.status == "failed" and run.error == "cancelled by user"):
                return
            if note:
                run.note = note
            if status in ("succeeded", "failed", "lost"):
                self._terminal(run, status, error)
            else:
                run.status = status
                run.error = error
                run.log_exists = self._log_file(run_id).is_file()
            self._save()

    def _log_file(self, run_id: str) -> Path:
        return self.root / RUN_LOG_DIR / f"{run_id}.log"

    def _terminal(self, run: models.RunStatus, status: str, error: str) -> None:
        """Record a terminal outcome (the caller holds the lock).

        Every terminal transition - the worker's own update and a user
        cancellation alike - funnels through here so the registry never
        keeps a stale progress bar or a missing log link on a finished run.
        """
        run.status = status
        run.error = error
        run.finished_at = now()
        run.progress = None  # a finished run shows its outcome, not its step count
        run.log_exists = self._log_file(run.id).is_file()

    def list_for(self, account: str | None = None, season: str | None = None) -> list[models.RunStatus]:
        with self._lock:
            runs = [run for run in self.runs.values() if (account is None or run.account == account) and (season is None or run.season == season)]
            runs = [self.with_progress(run) for run in runs]
        return sorted(runs, key=lambda r: r.started_at, reverse=True)
