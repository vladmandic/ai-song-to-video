"""Workflow 6 - generate caption (docs/PLAN-4.md phase A).

One LLM call per episode turns the episode prompt (PLAN-3 output) plus the
series bible into a short platform-ready post text (caption + hashtags).
Saved next to the prompt as <season>-<episode>.caption.txt. Idempotent:
existing captions skipped unless --force; failures do not abort the season.
Run: `python -m app.caption` or `socials caption`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app import config
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log

CAPTION_SYSTEM = (
    "You are a social media writer for a short episodic music video series."
    " Reply with plain text only: a short platform-ready post (a few sentences,"
    " engaging, no preamble), then a blank line and 4-8 relevant hashtags."
    " Do not invent plot beyond the episode narrative."
)


def caption_path(prompt_dir: Path, season: str, episode: str) -> Path:
    """Caption file next to the episode prompt file."""
    return prompt_dir / f"{season}-{episode}.caption.txt"


def prompt_body(prompt_file: Path) -> str:
    """The prompt body (after the header separator); the creative source text."""
    text = prompt_file.read_text(encoding="utf-8")
    _, sep, rest = text.partition("-----8<-----\n")
    if not sep:
        msg = f"{prompt_file.name}: not a PLAN-3 prompt file (no body separator)"
        raise ValueError(msg)
    return rest.strip()


def build_prompt(cfg: Any, character: dict[str, Any], body: str, tags: str = "") -> str:
    parts = [
        f"Prompt hints: {cfg.prompt_hints or '(none given)'}",
        f"Song: {cfg.song}. Character: {character.get('name', 'the main character')}.",
        f"Episode narrative:\n{body}",
        "Write the post for this episode.",
    ]
    if tags:
        parts.append(
            f"Use exactly these hashtags at the end of the post (as given, in"
            f" this order, do not add or drop any): {tags}"
        )
    return "\n".join(parts)


def captions(root: Path, account: str, season: str, force: bool, tags: str = "") -> int:
    cfg = load_season_config(root, account, config.validate_season(season))
    dirs = season_dirs(root, account, cfg.season)
    episodes = _load_episodes(dirs["analysis"] / "episodes.json")
    character_path = dirs["image_analysis"] / "character.json"
    character: dict[str, Any] = {}
    if character_path.is_file():
        character = json.loads(character_path.read_text(encoding="utf-8"))
    project = config.load_project_config(root)

    failures = 0
    for episode_id in episodes:
        prompt_file = dirs["prompt"] / f"{cfg.season}-{episode_id}.txt"
        out = caption_path(dirs["prompt"], cfg.season, episode_id)
        if out.is_file() and not force:
            log.info("skip existing %s (--force to redo)", out.name)
            continue
        if not prompt_file.is_file():
            failures += 1
            log.error(
                "episode %s: no prompt file %s (run prompts first)", episode_id, prompt_file.name
            )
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
        except llm_tools.LlmError as exc:
            failures += 1
            log.error("episode %s: %s", episode_id, exc)
            continue
        out.write_text(text + "\n", encoding="utf-8")
        log.info("caption %s -> %s: '%s'", episode_id, out.name, text)
    if failures:
        log.error("%d caption(s) failed", failures)
        return 1
    return 0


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
    parser = argparse.ArgumentParser(
        prog="socials caption", description="Generate episode captions"
    )
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--force", action="store_true", help="regenerate existing captions")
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
        return captions(Path(args.project_root), args.account, args.season, bool(args.force), tags)
    except (ConfigError, ValueError, llm_tools.LlmError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
