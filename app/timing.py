"""Phase time breakdown for `socials` runs.

Workflows call ``timing.mark("name", seconds)`` for the phases they time; the
CLI (and standalone module entrypoints) then log the total plus every recorded
phase in one ``time: total=... name=... ...`` line.
"""

from __future__ import annotations

from app.logger import log

_breakdown: dict[str, float] = {}


def mark(name: str, seconds: float) -> None:
    """Accumulate one phase duration under *name* (repeats add up)."""
    _breakdown[name] = _breakdown.get(name, 0.0) + seconds


def log_time(total: float) -> None:
    """Log ``Timing: total=<s> <phase>=<s> ...`` for every recorded phase."""
    parts = " ".join(f"{name}={seconds:.2f}" for name, seconds in _breakdown.items())
    log.info("Timing: total=%.2f%s", total, f" {parts}" if parts else "")
