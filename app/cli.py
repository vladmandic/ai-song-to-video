"""Orchestrator: `socials <step> ...` dispatches to workflow modules.

Each workflow stays a standalone module (`python -m app.<name>`); this is a
thin subcommand router so both invocation styles share one parser surface.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

from app.logger import log

HELP = """socials - episodic music video generator

usage: socials <command> [options]

commands:
  init           initialize a season project
  audio          analyze season audio
  asr            extract vocals + lyrics
  image          analyze character/style images
  prompts        generate per-episode video prompts
  caption        generate per-episode post captions
  video          generate episode videos + manifest
  serve          run the REST API server

run `socials <command> --help` for per-command options.
"""


def _dispatch() -> dict[str, Callable[[list[str] | None], int]]:
    from app import analyze, analyze_image, asr, caption, init, prompts, server, video

    return {
        "init": init.main,
        "audio": analyze.main,
        "image": analyze_image.main,
        "asr": asr.main,
        "prompts": prompts.main,
        "caption": caption.main,
        "video": video.main,
        "serve": server.main,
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
    from app import ffmpeg as ffmpeg_tools
    from app import llm as llm_tools

    started = time.monotonic()
    code = handler(rest)
    log.info(
        "time: total=%.2f ffmpeg=%.2f llm=%.2f",
        time.monotonic() - started,
        ffmpeg_tools.ffmpeg_time(),
        llm_tools.llm_time(),
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
