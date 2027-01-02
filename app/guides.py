"""Guides workflow - season bible + per-episode guidelines (docs/PLAN-3.md).

First stage of the prompt pipeline: one LLM call for the season series bible
(prompt/<season>-summary.json) and one per episode for its guideline
(prompt/<season>-<episode>-summary.json). Per-episode tweak values (lyrics
text share, narrative-caption share, camera cuts, character presence -
sampled within the season's ranges) are rolled here and baked into each
guideline's "tweaks" field, which
the prompts workflow reads verbatim; editing the ranges and rerunning with
--force re-rolls and regenerates. Guides are human-editable (web UI, direct
JSON edits) before prompts run. Run: `python -m app.guides` or
`socials guides`.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any

from app import config, progress
from app import llm as llm_tools
from app.config import ConfigError
from app.logger import log
from app.prompts import (
    extract_lyric_hints,
    format_arc,
    format_prior_arc,
    generate_episode_summary,
    generate_season_summary,
    is_story,
    load_season_context,
    resolve_tweak_ranges,
)


def guides(
    root: Path,
    account: str,
    season: str,
    force: bool,
    text_range: tuple[int, int] | None = None,
    narrative_range: tuple[int, int] | None = None,
    cuts_range: tuple[int, int] | None = None,
    character_range: tuple[int, int] | None = None,
) -> int:
    """Generate (or reuse) the season bible and every episode guideline."""
    ctx = load_season_context(root, account, season)
    cfg = ctx.cfg
    tweak_text, tweak_narrative, tweak_cuts, tweak_character = resolve_tweak_ranges(text_range, narrative_range, cuts_range, character_range, cfg)
    prompt_dir = ctx.dirs["prompt"]
    # every LLM action is one progress step: the season bible plus one
    # guideline per episode; skips/reuse/failures still advance the bar
    steps = 1 + len(ctx.episodes)
    done = 0
    did_work = False  # any guideline generated; an all-reused pass exits EXIT_REUSED
    progress.begin(steps, "guides")
    # generate_season_summary reuses the cached bible when it parses; mirror
    # that check here so a pure-reuse run can report EXIT_REUSED
    season_reused = not force and bool(_load_json(prompt_dir / f"{cfg.season}-summary.json"))
    season_summary = generate_season_summary(cfg, ctx.project.llm, ctx.insights, ctx.character, ctx.style, prompt_dir, force)
    if not season_reused:
        did_work = True
    done += 1
    progress.report(done, steps, "season bible")
    failures = 0
    # sequential episode loop: each episode writes its guideline from the
    # season bible plus where the previous ones left off (condensed)
    prior: list[dict[str, Any]] = []
    for episode in ctx.episodes:
        # a cancelled run stops here; the in-flight call unwinds and the
        # remaining episodes never get submitted
        progress.raise_if_cancelled()
        try:
            episode_id = config.validate_episode(str(episode.get("id", "")))
            out = prompt_dir / f"{cfg.season}-{episode_id}-summary.json"
            if out.is_file() and not force:
                cached = _load_json(out)
                if cached is not None:
                    # a corrupt cache must NOT count as reused: the prompts
                    # stage reads None for the same file and dead-locks the
                    # season until a --force run. Fall through to generation.
                    log.info("Guides: reuse file='%s'", out.name)
                    prior.append(
                        {
                            "id": episode_id,
                            "summary": cached.get("summary", ""),
                            "beats": cached.get("beats", []),
                        }
                    )
                    done += 1
                    progress.report(done, steps, f"{episode_id} reused")
                    continue
                log.warning("Guides: episode='%s' summary unreadable; regenerating file='%s'", episode_id, out.name)
            position = format_arc(episode_id, ctx.episodes)
            prior_lines = format_prior_arc(prior) or None
            start, end = float(episode["start"]), float(episode["end"])
            # roll this episode's tweak values within the season's ranges and
            # bake them into the guideline; the prompts workflow consumes them
            # verbatim and the log keeps the variance traceable. Story seasons
            # have no lyric cues, so the lyrics text-share tweak does not exist
            # there; the narrative-caption budget exists in both modes.
            tweaks: dict[str, int] = {
                "cuts": random.randint(*tweak_cuts),
                "character_pct": random.randint(*tweak_character),
                "narrative_share": random.randint(*tweak_narrative),
            }
            if is_story(cfg):
                log.info(
                    "Guides: episode='%s' narrative_share=%d cuts=%d character_pct=%d",
                    episode_id,
                    tweaks["narrative_share"],
                    tweaks["cuts"],
                    tweaks["character_pct"],
                )
            else:
                tweaks["text_share"] = random.randint(*tweak_text)
                log.info(
                    "Guides: episode='%s' text_share=%d narrative_share=%d cuts=%d character_pct=%d",
                    episode_id,
                    tweaks["text_share"],
                    tweaks["narrative_share"],
                    tweaks["cuts"],
                    tweaks["character_pct"],
                )
            hints = extract_lyric_hints(ctx.aligned, start, end) if ctx.aligned else []
            generate_episode_summary(
                cfg,
                ctx.project.llm,
                season_summary,
                ctx.insights,
                ctx.character,
                episode,
                hints,
                prompt_dir,
                force,
                position=position,
                prior_lines=prior_lines,
                tweaks=tweaks,
            )
            # generate_episode_summary only reaches its LLM call when there
            # was no valid cached guideline (the reuse branch continued above)
            did_work = True
            done += 1
            progress.report(done, steps, f"{episode_id} guideline")
        except (llm_tools.LlmError, ConfigError, KeyError, ValueError, OSError) as exc:
            # OSError too: an unwritable prompt dir fails this episode only,
            # never the whole season loop (the caption workflow does the same)
            failures += 1
            label = episode.get("id", "?") if isinstance(episode, dict) else "?"
            log.error("Guides: episode='%s' failed error='%s'", label, exc)
            # no guideline this run: the NEXT episode's prior-episode context
            # skips the failure (the arc has a gap)
            done += 1
            progress.report(done, steps, f"{label} failed")
            continue
        # the written guideline feeds the next episode's arc context
        written = _load_json(out)
        if written:
            prior.append(
                {
                    "id": episode_id,
                    "summary": written.get("summary", ""),
                    "beats": written.get("beats", []),
                }
            )
    if failures:
        msg = f"Guides: failed episodes={failures}"
        log.error(msg)
        return 1
    log.info("Guides: complete episodes=%d", len(ctx.episodes))
    return config.EXIT_REUSED if not did_work else 0


def _load_json(path: Path) -> dict[str, Any] | None:
    """Best-effort JSON dict load of a guideline file.

    A missing file is the normal pre-generation state (new project): a silent
    cache miss. Only an actually unreadable or corrupt file warns.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("Guides: file='%s' unreadable error='%s'", path.name, exc)
        return None
    return data if isinstance(data, dict) else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="socials guides",
        description="Generate the season bible and per-episode guidelines",
    )
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument(
        "--force",
        action="store_true",
        help="regenerate existing guides (re-rolls the per-episode tweak values)",
    )
    parser.add_argument(
        "--text-share-min",
        type=int,
        default=None,
        metavar="0-100",
        help="override: lower bound of the per-episode on-screen-text share range (season config)",
    )
    parser.add_argument(
        "--text-share-max",
        type=int,
        default=None,
        metavar="0-100",
        help="override: upper bound of the per-episode lyrics on-screen-text share range (season config)",
    )
    parser.add_argument(
        "--narrative-share-min",
        type=int,
        default=None,
        metavar="0-100",
        help="override: lower bound of the per-episode narrative-caption share range (season config)",
    )
    parser.add_argument(
        "--narrative-share-max",
        type=int,
        default=None,
        metavar="0-100",
        help="override: upper bound of the per-episode narrative-caption share range (season config)",
    )
    parser.add_argument(
        "--cuts-min",
        type=int,
        default=None,
        metavar="0-10",
        help="override: lower bound of the per-episode camera-cuts range (season config)",
    )
    parser.add_argument(
        "--cuts-max",
        type=int,
        default=None,
        metavar="0-10",
        help="override: upper bound of the per-episode camera-cuts range (season config)",
    )
    parser.add_argument(
        "--character-min",
        type=int,
        default=None,
        metavar="0-100",
        help="override: lower bound of the per-episode character-presence range (season config)",
    )
    parser.add_argument(
        "--character-max",
        type=int,
        default=None,
        metavar="0-100",
        help="override: upper bound of the per-episode character-presence range (season config)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    text_range = (args.text_share_min, args.text_share_max) if args.text_share_min is not None and args.text_share_max is not None else None
    narrative_range = (args.narrative_share_min, args.narrative_share_max) if args.narrative_share_min is not None and args.narrative_share_max is not None else None
    cuts_range = (args.cuts_min, args.cuts_max) if args.cuts_min is not None and args.cuts_max is not None else None
    character_range = (args.character_min, args.character_max) if args.character_min is not None and args.character_max is not None else None
    try:
        return guides(
            Path(args.project_root),
            args.account,
            args.season,
            bool(args.force),
            text_range=text_range,
            narrative_range=narrative_range,
            cuts_range=cuts_range,
            character_range=character_range,
        )
    except (ConfigError, llm_tools.LlmError) as exc:
        log.error("Guides: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
