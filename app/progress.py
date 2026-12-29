"""Structured progress reporting for workflow runs.

Workflows know exactly which actions remain (episode summaries, per-episode
renders, ...); this module lets them publish that as ``(done, total, label)``
so the UI can show a real progress bar instead of log-scraping.

Reporting is thread-keyed: server runs execute on ``asyncio.to_thread``
workers whose thread name is the run id (``run-<id>``, see app/server.py);
standalone CLI runs simply fall back to the main thread and only log.
"""

from __future__ import annotations

import threading
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

from app.logger import log

RUN_ID_PREFIX = "run-"


@dataclass(slots=True)
class Progress:
    """One workflow's progress: completed steps out of the total, plus label."""

    done: int
    total: int
    label: str = ""


class Aborted(Exception):
    """Raised inside a cancelled run; unwinds the workflow without retrying."""


_lock = threading.Lock()
_latest: dict[str, Progress] = {}
_cancel: dict[str, threading.Event] = {}
# a long-lived `socials serve` mints a fresh run id per run; keep both maps
# bounded instead of growing for the lifetime of the process
MAX_TRACKED_RUNS = 1024


def _evict(mapping: MutableMapping[str, Any]) -> None:  # caller holds _lock
    """Drop the oldest entries until *mapping* fits the tracked-run cap."""
    while len(mapping) > MAX_TRACKED_RUNS:
        mapping.pop(next(iter(mapping)), None)


def _current_run_id() -> str | None:
    """The run id of the calling worker thread, when it is a server run."""
    name = threading.current_thread().name
    return name[len(RUN_ID_PREFIX) :] if name.startswith(RUN_ID_PREFIX) else None


def report(done: int, total: int, label: str = "") -> None:
    """Record and log one progress step.

    Called from workflow code right when an action completes (or is skipped -
    a skipped action still advances the bar, so the run always reaches total).
    """
    progress = Progress(done=done, total=total, label=label)
    log.info("progress: %d/%d %s", done, total, label)
    run_id = _current_run_id()
    if run_id is not None:
        with _lock:
            _latest[run_id] = progress
            _evict(_latest)


def forget(run_id: str) -> None:
    """Drop a finished run's progress record.

    The cancel event stays registered: ``cancelled()`` is still meaningful
    after the run ended (the UI reports "cancelled by user" from it), and an
    unset event costs far less than a progress record.
    """
    with _lock:
        _latest.pop(run_id, None)


def get(run_id: str) -> Progress | None:
    """The latest progress for *run_id*, when the server captured any."""
    with _lock:
        return _latest.get(run_id)


def begin(total: int, label: str = "") -> None:
    """Announce the planned step count at the start of a workflow run."""
    report(0, total, label)


# --- cancellation -----------------------------------------------------------
# Workflows are polled between steps and LLM calls are gated on the run's
# event, so an abort stops new work at the next checkpoint; a single in-flight
# HTTP request runs to completion, but nothing else is submitted after it.


def request_cancel(run_id: str) -> None:
    """Ask run *run_id* to stop at its next checkpoint (idempotent)."""
    with _lock:
        event = _cancel.setdefault(run_id, threading.Event())
        _evict(_cancel)
    event.set()


def cancelled(run_id: str) -> bool:
    """True when a cancellation was requested for *run_id*."""
    with _lock:
        event = _cancel.get(run_id)
    return event is not None and event.is_set()


def current() -> str | None:
    """The run id of the calling worker thread, when it is a server run."""
    return _current_run_id()


def raise_if_cancelled() -> None:
    """Raise Aborted when the calling thread hosts a cancelled run.

    No-op outside a server run, so CLI invocations never abort.
    """
    run_id = _current_run_id()
    if run_id is not None and cancelled(run_id):
        raise Aborted(f"run {run_id} cancelled")
