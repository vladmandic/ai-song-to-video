"""Structured progress reporting for workflow runs.

Workflows know exactly which actions remain (episode summaries, per-episode
renders, ...); this module lets them publish that as ``(done, total, label)``
so the UI can show a real progress bar instead of log-scraping.

Reporting is thread-keyed: server runs execute on ``asyncio.to_thread``
workers whose thread name is the run id (``run-<id>``, see app/server.py);
standalone CLI runs simply fall back to the main thread and only log.

While a terminal is attached, every workflow also renders a live rich
progress bar (rich.progress) for its ``begin()`` .. ``report()`` sequence:
one Progress+Live per thread, so concurrent server runs each get their own
bar and the log lines keep flowing above it. Non-terminal contexts (pytest,
redirected output, the per-run log files) keep the pure log-line behavior.
"""

from __future__ import annotations

import atexit
import contextlib
import threading
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import Any

from rich.live import Live
from rich.progress import BarColumn, MofNCompleteColumn, TaskID, TextColumn, TimeElapsedColumn

# aliased: this module defines its own Progress dataclass for the run registry
from rich.progress import Progress as RichProgress

from app.logger import console, log

RUN_ID_PREFIX = "run-"


@dataclass(slots=True)
class Progress:
    """One workflow's progress: completed steps out of the total, plus label.

    ``detail`` is the intra-step fraction (0..1) of the CURRENT step, for
    tools that report live progress inside a job (tela serve jobs expose a
    0..100 percentage). The UI combines it with ``done`` for a smooth bar
    while the integer counters only move when a step completes.
    """

    done: int
    total: int
    label: str = ""
    detail: float = 0.0
    # name of the step the `detail` fraction belongs to (the episode id a
    # tela job is rendering); empty when nothing reports an intra-step amount
    step: str = ""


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


# --- live rich progress bars -------------------------------------------------


@dataclass(slots=True)
class _Bar:
    """One thread's live rich progress display for its workflow."""

    progress: RichProgress
    live: Live
    task: TaskID
    done: int = 0


_bars: dict[str, _Bar] = {}
_bars_lock = threading.Lock()


def _stop_bar(entry: _Bar) -> None:
    with contextlib.suppress(Exception):
        entry.live.stop()


def _stop_all_bars() -> None:
    with _bars_lock:
        bars = list(_bars.values())
        _bars.clear()
    for entry in bars:
        _stop_bar(entry)


atexit.register(_stop_all_bars)


def _start_bar(total: int, label: str) -> None:
    """Render a live progress bar for the calling thread's workflow.

    Best effort: any display failure (closed console, exotic terminal)
    silently degrades to the log-line behavior. A bar from an earlier run of
    the same thread is stopped first.
    """
    key = threading.current_thread().name
    with _bars_lock:
        stale = _bars.pop(key, None)
    if stale is not None:
        _stop_bar(stale)
    if total < 1 or not console.is_terminal:
        return
    try:
        rp = RichProgress(
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            # the trailing column carries the per-step label: the prefix stays
            # the fixed step name for the whole run
            TextColumn("{task.fields[note]}"),
            console=console,
        )
        live = Live(rp, console=console)
        live.start()
        task = rp.add_task(label, total=total, note="")
        with _bars_lock:
            _bars[key] = _Bar(progress=rp, live=live, task=task)
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def _update_bar(done: int, total: int, label: str, fraction: float = 0.0) -> None:
    """Advance the calling thread's bar, when it has one.

    The prefix is FIXED: it stays the step name given to ``begin()``. The
    per-step label is appended at the END of the line (the ``note`` task
    field of the trailing column) so the prefix never changes mid-run.
    """
    entry = _bars.get(threading.current_thread().name)
    if entry is None:
        return
    entry.done = done
    with contextlib.suppress(Exception):
        entry.progress.update(entry.task, completed=done + fraction, total=total, note=label)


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
    # a live bar already shows this step on screen: the log line drops to
    # DEBUG there; without a bar (redirected output, non-terminal contexts)
    # it stays INFO so the run log keeps the trace
    if _bars.get(threading.current_thread().name) is not None:
        log.debug("Progress: done=%d/%d label='%s'", done, total, label)
    else:
        log.info("Progress: done=%d/%d label='%s'", done, total, label)
    run_id = _current_run_id()
    if run_id is not None:
        with _lock:
            _latest[run_id] = progress
            _evict(_latest)
    _update_bar(done, total, label)


def forget(run_id: str) -> None:
    """Drop a finished run's progress record.

    The cancel event stays registered: ``cancelled()`` is still meaningful
    after the run ended (the UI reports "cancelled by user" from it), and an
    unset event costs far less than a progress record.
    """
    with _lock:
        _latest.pop(run_id, None)
    key = f"{RUN_ID_PREFIX}{run_id}"
    with _bars_lock:
        display = _bars.pop(key, None)
    if display is not None:
        _stop_bar(display)


def get(run_id: str) -> Progress | None:
    """The latest progress for *run_id*, when the server captured any."""
    with _lock:
        return _latest.get(run_id)


def begin(total: int, label: str = "") -> None:
    """Announce the planned step count at the start of a workflow run.

    Also opens the live rich progress bar for the run (terminal contexts
    only); every later ``report()`` advances it.
    """
    _start_bar(total, label)
    report(0, total, label)


def set_detail(fraction: float, step: str = "") -> None:
    """Record intra-step progress (0..1) for the calling thread's run.

    Called from tools that expose a live percentage inside the current step
    (tela serve job polling): it moves no counters and logs nothing - the
    stored latest record simply gains a fractional advance the UI renders
    between ``done`` and ``done + 1``, plus *step*: the name of the step the
    fraction belongs to (an episode id), so the UI can show which item is
    rendering. A no-op outside a server run or when the run has not reported
    a step yet.
    """
    frac = min(1.0, max(0.0, float(fraction)))
    run_id = _current_run_id()
    if run_id is not None:
        with _lock:
            state = _latest.get(run_id)
            if state is not None:
                state.detail = frac
                if step:
                    state.step = step
    # the bar exists on CLI threads too (no run id there): move it as well
    display = _bars.get(threading.current_thread().name)
    if display is not None:
        with contextlib.suppress(Exception):
            display.progress.update(display.task, completed=display.done + frac)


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
