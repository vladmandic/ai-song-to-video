"""Workflow 6 - generate caption (docs/PLAN-4.md phase A).

One LLM call per episode turns the episode prompt (PLAN-3 output) plus the
series bible into a short platform-ready post text (caption + hashtags).
Saved next to the prompt as <season>-<episode>.caption.txt. Idempotent:
existing captions skipped unless --force; a regenerated prompt (recorded in
the <season>-<episode>.caption.sha sidecar) invalidates the cached caption.
Failures do not abort the season. Run: `python -m app.caption` or `socials caption`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app import config, progress
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log
from app.prompts import BODY_SEP, hints_directive, is_story, story_directive
from app.video import parse_episodes_filter, prompt_sha256

CAPTION_SYSTEM = (
    "You are a social media writer for a short episodic music video series."
    " Reply with plain text only: a short platform-ready post (a few sentences,"
    " engaging, no preamble), then a blank line and 4-8 relevant hashtags."
    " Do not invent plot beyond the episode narrative."
)


def caption_path(prompt_dir: Path, season: str, episode: str) -> Path:
    """Caption file next to the episode prompt file."""
    return prompt_dir / f"{season}-{episode}.caption.txt"


def caption_sha_path(prompt_dir: Path, season: str, episode: str) -> Path:
    """Sidecar recording the prompt sha the caption was generated from."""
    return prompt_dir / f"{season}-{episode}.caption.sha"


def prompt_body(prompt_file: Path) -> str:
    """The prompt body (after the header separator); the creative source text."""
    text = prompt_file.read_text(encoding="utf-8")
    _, sep, rest = text.partition(BODY_SEP)
    if not sep:
        msg = f"{prompt_file.name}: not a PLAN-3 prompt file (no body separator)"
        raise ValueError(msg)
    return rest.strip()


def build_prompt(cfg: Any, character: dict[str, Any], body: str, tags: str = "") -> str:
    character_line = f"Character: {character.get('name', 'the main character')}."
    if not is_story(cfg):
        # a story season has no song: "Song: ." would be a dangling empty line,
        # and the caption writer needs the story context the other stages get
        character_line = f"Song: {cfg.song}. {character_line}"
    parts = [
        *hints_directive(cfg),
        *story_directive(cfg),
        character_line,
        f"Episode narrative:\n{body}",
        "Write the post for this episode.",
    ]
    if tags:
        parts.append(f"Use exactly these hashtags at the end of the post (as given, in this order, do not add or drop any): {tags}")
    return "\n".join(parts)


def captions(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
    # an episode filter scopes the LLM calls; other episodes are skipped
    selected: list[str] | None = parse_episodes_filter(episodes) if episodes else None
    cfg = load_season_config(root, account, config.validate_season(season))
    dirs = season_dirs(root, account, cfg.season)
    episode_ids = _load_episodes(dirs["analysis"] / "episodes.json")
    character_path = dirs["image_analysis"] / "character.json"
    character: dict[str, Any] = {}
    if character_path.is_file():
        loaded = json.loads(character_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            # build_prompt calls .get() on it: an array/scalar payload would
            # otherwise raise an uncaught AttributeError inside the loop
            msg = f"{character_path}: not a JSON object; re-run the character analysis"
            raise ConfigError(msg)
        character = loaded
    project = config.load_project_config(root)

    failures = 0
    steps = len(episode_ids)
    done = 0
    did_work = False  # any caption generated; an all-skipped pass exits EXIT_REUSED
    progress.begin(steps, "captions")
    for episode_id in episode_ids:
        # a cancelled run stops here; no further captions are submitted
        progress.raise_if_cancelled()
        if selected is not None and episode_id not in selected:
            log.info("Caption: skipping outside episodes filter episode='%s'", episode_id)
            done += 1
            progress.report(done, steps, f"{episode_id} skipped")
            continue
        prompt_file = dirs["prompt"] / f"{cfg.season}-{episode_id}.txt"
        out = caption_path(dirs["prompt"], cfg.season, episode_id)
        if out.is_file() and not force:
            # a regenerated prompt (different sha) invalidates the caption:
            # caption must describe the CURRENT episode narrative. A caption
            # with no recorded sha is not provably stale by content (a legacy
            # artifact), so it is kept - unless the prompt file is NEWER than
            # the caption, which is provable without a sidecar. Without that
            # fallback a cleaned-up sidecar froze the caption forever.
            sha_sidecar = caption_sha_path(dirs["prompt"], cfg.season, episode_id)
            try:
                recorded = sha_sidecar.read_text(encoding="utf-8").strip()
            except OSError:
                recorded = ""
            if not prompt_file.is_file():
                stale = False
            elif recorded:
                stale = recorded != prompt_sha256(prompt_file)
            else:
                stale = prompt_file.stat().st_mtime > out.stat().st_mtime
            if not stale:
                log.info("Caption: skipping existing file='%s'", out.name)
                done += 1
                progress.report(done, steps, f"{episode_id} skipped")
                continue
            log.info("Caption: prompt changed; regenerating stale caption file='%s'", out.name)
        if not prompt_file.is_file():
            failures += 1
            log.error("Caption: episode='%s' no prompt file='%s' (run prompts first)", episode_id, prompt_file.name)
            done += 1
            progress.report(done, steps, f"{episode_id} failed")
            continue
        try:
            body = prompt_body(prompt_file)
            text = llm_tools.chat(
                project.llm,
                CAPTION_SYSTEM,
                build_prompt(cfg, character, body, tags),
                capture=dirs["prompt"],
            )
            text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
            # the caption + its sha sidecar are part of the same per-episode
            # failure envelope: an unwritable prompt dir fails this episode
            # only, never the whole season loop
            out.write_text(text + "\n", encoding="utf-8")
            caption_sha_path(dirs["prompt"], cfg.season, episode_id).write_text(prompt_sha256(prompt_file) + "\n", encoding="utf-8")
            did_work = True
        # a malformed prompt file or an unwritable directory fails this
        # episode only; the season continues like the other per-episode paths
        except (llm_tools.LlmError, ValueError, OSError) as exc:
            failures += 1
            log.error("Caption: episode='%s' failed error='%s'", episode_id, exc)
            done += 1
            progress.report(done, steps, f"{episode_id} failed")
            continue
        log.info("Caption: episode='%s' file='%s' text='%s'", episode_id, out.name, text)
        done += 1
        progress.report(done, steps, f"{episode_id} caption")
    if failures:
        log.error("Caption: failed captions=%d", failures)
        return 1
    return config.EXIT_REUSED if not did_work else 0


def _load_episodes(episodes_file: Path) -> list[str]:
    if not episodes_file.is_file():
        msg = f"{episodes_file}: not found (run analyze first)"
        raise ConfigError(msg)
    data = json.loads(episodes_file.read_text(encoding="utf-8"))
    episodes = data.get("episodes")
    if not isinstance(episodes, list) or not episodes:
        msg = f"{episodes_file}: no episodes listed"
        raise ConfigError(msg)
    if not all(isinstance(entry, dict) for entry in episodes):
        msg = f"{episodes_file}: episode entries must be JSON objects"
        raise ConfigError(msg)
    return [config.validate_episode(str(entry.get("id", ""))) for entry in episodes]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials caption", description="Generate episode captions")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--force", action="store_true", help="regenerate existing captions")
    parser.add_argument("--episodes", default="", help="comma-separated episode filter (e01,e03)")
    parser.add_argument(
        "--tags",
        default="",
        help="hashtags to use verbatim instead of auto-generated ones (comma or space separated)",
    )
    return parser


def normalize_tags(raw: str) -> str:
    """Split on commas/whitespace and normalize to space-separated hashtags."""
    parts = [p for p in (t.strip() for t in raw.replace(",", " ").split()) if p]
    return " ".join(p if p.startswith("#") else f"#{p}" for p in parts)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        tags = normalize_tags(str(args.tags))
        return captions(
            Path(args.project_root),
            args.account,
            args.season,
            bool(args.force),
            tags,
            episodes=str(args.episodes),
        )
    except (ConfigError, ValueError, llm_tools.LlmError) as exc:
        log.error("Caption: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
