"""Workflow 4 - analyze character/style images (docs/PLAN-2.md phase C).

Feeds image/char-*.jpg (required) and image/style-*.jpg (optional) to the
vision LLM; writes image/analysis/character.json (series bible + separate
short character-description for PixVerse) and image/analysis/style.json.
Usage: `python -m app.analyze_image` or `socials image`.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from app import config, progress
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log

CHARACTER_SYSTEM = (
    "You are a character designer building a series bible for an episodic music"
    " video. Reply with strict JSON only, no prose. Keys: name (string),"
    " description (canonical appearance paragraph), appearance (array of short"
    " appearance tokens), palette (array of colors), outfit (string),"
    " camera-language (string), character-description (one short sentence:"
    " the compact description passed to the video model with the reference"
    " image)."
)
STYLE_SYSTEM = (
    "You are a visual style analyst for an episodic music video. Reply with"
    " strict JSON only, no prose. Keys: style (string), palette (array of"
    " colors), lighting (string), mood (string), rendering (string)."
)


def validate_character(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        msg = "character analysis must be a JSON object"
        raise ValueError(msg)
    for key in ("name", "description", "character-description"):
        if not isinstance(data.get(key), str) or not data.get(key):
            msg = f"character analysis missing string field '{key}'"
            raise ValueError(msg)
    for key in ("appearance", "palette"):
        if not isinstance(data.get(key), list) or not data[key]:
            msg = f"character analysis missing non-empty list '{key}'"
            raise ValueError(msg)
    return data


def validate_style(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        msg = "style analysis must be a JSON object"
        raise ValueError(msg)
    for key in ("style", "lighting", "mood", "rendering"):
        if not isinstance(data.get(key), str) or not data.get(key):
            msg = f"style analysis missing string field '{key}'"
            raise ValueError(msg)
    if not isinstance(data.get("palette"), list) or not data["palette"]:
        msg = "style analysis missing non-empty list 'palette'"
        raise ValueError(msg)
    return data


def find_char_images(image_dir: Path) -> list[Path]:
    """Character images (image/char-*) are required; fail with a clear error."""
    images = sorted(image_dir.glob("char-*"))
    images = [p for p in images if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
    if not images:
        msg = f"no character images (char-*) found in {image_dir}; run init first"
        raise ConfigError(msg)
    return images


def find_style_images(image_dir: Path) -> list[Path]:
    images = sorted(image_dir.glob("style-*"))
    return [p for p in images if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]


def analyze_image(root: Path, account: str, season: str, force: bool) -> int:
    cfg = load_season_config(root, account, config.validate_season(season))
    dirs = season_dirs(root, account, cfg.season)
    image_dir = dirs["image"]
    char_images = find_char_images(image_dir)
    style_images = find_style_images(image_dir)
    project = config.load_project_config(root)

    character_path = dirs["image_analysis"] / "character.json"
    steps = 2  # character analysis + style analysis
    done = 0
    progress.begin(steps, "image analysis")
    fresh = (
        not force
        and character_path.is_file()
        and all(character_path.stat().st_mtime >= img.stat().st_mtime for img in char_images)
    )
    if fresh:
        log.info("reusing %s (--force to redo)", character_path.name)
        done += 1
        progress.report(done, steps, "character reused")
    else:
        prompt = "Analyze the attached character image(s) and build the series bible."
        character = llm_tools.chat_json(
            project.llm,
            CHARACTER_SYSTEM,
            prompt,
            validate=validate_character,
            images=char_images,
            capture=dirs["image_analysis"],
        )
        # a manually configured name wins over the LLM-invented one
        if cfg.character_name:
            character["name"] = cfg.character_name
        config.save_json(character_path, character)
        log.info("character: %s", character_path)
    done += 1
    progress.report(done, steps, "character analysis")

    # config.name override can change after an analysis was already cached
    if cfg.character_name and character_path.is_file():
        character = config.load_json(character_path)
        if isinstance(character, dict) and character.get("name") != cfg.character_name:
            character["name"] = cfg.character_name
            config.save_json(character_path, character)
            log.info('character name from config: name="%s"', cfg.character_name)

    style_path = dirs["image_analysis"] / "style.json"
    if not style_images:
        log.info("no style images (style-*); skipping style analysis")
        return 0
    fresh_style = (
        not force
        and style_path.is_file()
        and all(style_path.stat().st_mtime >= img.stat().st_mtime for img in style_images)
    )
    if fresh_style:
        log.info("reusing %s (--force to redo)", style_path.name)
        progress.report(steps, steps, "style reused")
        return 0
    style = llm_tools.chat_json(
        project.llm,
        STYLE_SYSTEM,
        "Analyze the attached image(s) as the season's visual style.",
        validate=validate_style,
        images=style_images,
        capture=dirs["image_analysis"],
    )
    config.save_json(style_path, style)
    log.info("style: %s", style_path)
    progress.report(steps, steps, "style analysis")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials image", description="Analyze season images")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--force", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return analyze_image(
            Path(args.project_root), args.account, config.validate_season(args.season), args.force
        )
    except (ConfigError, llm_tools.LlmError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
