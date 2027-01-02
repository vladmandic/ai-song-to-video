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
  madmom         beat/downbeat analysis (deterministic timing telemetry)
  asr            extract vocals + lyrics
  image          analyze character/style images
  guides         season bible + per-episode guidelines
  prompts        generate per-episode video prompts
  caption        generate per-episode post captions
  video          generate episode videos with the provider
  dlss           enhance the raw renders (denoise/interpolate/upscale) before finalize
  watermark      burn the watermark image into the raw renders
  finalize       re-mux, compress + concatenate the finished videos
  rename         rename a season and remap its artifact pointers
  serve          run the REST API server

run `socials <command> --help` for per-command options.
"""


def _dispatch() -> dict[str, Callable[[list[str] | None], int]]:
    from app import (
        analyze,
        analyze_image,
        asr,
        caption,
        dlss,
        finalize,
        guides,
        init,
        madmom,
        prompts,
        rename,
        server,
        video,
        watermark,
    )

    return {
        "init": init.main,
        "audio": analyze.main,
        "madmom": madmom.main,
        "image": analyze_image.main,
        "asr": asr.main,
        "guides": guides.main,
        "prompts": prompts.main,
        "caption": caption.main,
        "video": video.main,
        "dlss": dlss.main,
        "watermark": watermark.main,
        "finalize": finalize.main,
        "rename": rename.main,
        "serve": server.main,
    }


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # every invocation announces the app banner before anything else runs
    from app import APP_NAME, __version__

    log.info("Cli: name='%s' version='%s'", APP_NAME, __version__)
    commands = _dispatch()
    if not argv or argv[0] in ("-h", "--help", "help"):
        sys.stdout.write(HELP)  # no logger for the top-level banner; plain output is fine
        return 0 if argv else 1
    command, rest = argv[0], argv[1:]
    handler = commands.get(command)
    if handler is None:
        log.error("Cli: unknown command='%s' expected one of '%s'", command, ", ".join(commands))
        return 2
    from app import timing

    started = time.monotonic()
    code = handler(rest)
    timing.log_time(time.monotonic() - started)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
