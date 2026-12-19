"""Orchestrator: `socials <step> ...` dispatches to workflow modules.

Each workflow stays a standalone module (`python -m app.<name>`); this is a
thin subcommand router so both invocation styles share one parser surface.
"""

from __future__ import annotations

import sys
from collections.abc import Callable

from app.logger import log

HELP = """socials - episodic music video generator

usage: socials <command> [options]

commands:
  init           initialize a season project (workflow 1)
  analyze        analyze season audio (workflow 2)
  analyze-image  analyze character/style images (workflow 4, needs LLM vision)
  asr            extract vocals + lyrics (workflow 3, needs: uv sync --extra asr)

run `socials <command> --help` for per-command options.
"""


def _dispatch() -> dict[str, Callable[[list[str] | None], int]]:
    from app import analyze, analyze_image, asr, init

    return {
        "init": init.main,
        "analyze": analyze.main,
        "analyze-image": analyze_image.main,
        "asr": asr.main,
    }


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = _dispatch()
    if not argv or argv[0] in ("-h", "--help", "help"):
        sys.stdout.write(HELP)  # no logger for the top-level banner; plain output is fine
        return 0 if argv else 1
    command, rest = argv[0], argv[1:]
    handler = commands.get(command)
    if handler is None:
        log.error("unknown command '%s'; expected one of: %s", command, ", ".join(commands))
        return 2
    return handler(rest)


if __name__ == "__main__":
    raise SystemExit(main())
