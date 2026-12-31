"""Workflow 4 - analyze character/style images (docs/PLAN-2.md phase C).

Feeds image/char-*.jpg (required) and image/style-*.jpg (optional) to the
vision LLM; writes image/analysis/character.json (series bible + separate
short character-description for PixVerse) and image/analysis/style.json.
Each artifact gets a `<name>.sha` sidecar recording the sha256 of the images
it was built from, so replacing, editing or removing an image invalidates it.
Usage: `python -m app.analyze_image` or `socials image`.
"""

from __future__ import annotations

import argparse
import hashlib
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


def sources_path(artifact: Path) -> Path:
    """Sidecar recording the images an analysis was built from (`x.json` -> `x.sha`)."""
    return artifact.with_suffix(".sha")


def source_fingerprint(images: list[Path]) -> list[str]:
    """sha256sum-style lines ("<sha>  <name>") for the images behind an analysis."""
    return [f"{hashlib.sha256(img.read_bytes()).hexdigest()}  {img.name}" for img in sorted(images, key=lambda p: p.name)]


def _recorded_sources(artifact: Path) -> list[str] | None:
    """The recorded fingerprint lines, or None when absent/unreadable."""
    try:
        text = sources_path(artifact).read_text(encoding="utf-8")
    except OSError:
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines or None


def analysis_is_fresh(artifact: Path, images: list[Path]) -> bool:
    """True when *artifact* was built from exactly these images.

    The sidecar carries the sha256 of every source image, so replacing, editing
    or REMOVING an image invalidates the analysis - the mtime rule alone cannot
    see a removal at all (fewer images always satisfy "all are older"). An
    artifact with no sidecar (a project analyzed before this field existed) falls
    back to the mtime rule, which is weaker but better than re-analyzing.
    """
    if not artifact.is_file() or not images:
        return False
    recorded = _recorded_sources(artifact)
    if recorded is not None:
        return recorded == source_fingerprint(images)
    artifact_mtime = artifact.stat().st_mtime
    return all(artifact_mtime >= img.stat().st_mtime for img in images)


def record_sources(artifact: Path, images: list[Path]) -> None:
    """Persist the fingerprints the next staleness check compares against."""
    sources_path(artifact).write_text("\n".join(source_fingerprint(images)) + "\n", encoding="utf-8")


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
    fresh = not force and analysis_is_fresh(character_path, char_images)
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
        record_sources(character_path, char_images)
        log.info('character saved: file="%s"', character_path)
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
    fresh_style = not force and analysis_is_fresh(style_path, style_images)
    if fresh_style:
        log.info("reusing %s (--force to redo)", style_path.name)
        done += 1
        progress.report(done, steps, "style reused")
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
    record_sources(style_path, style_images)
    log.info('style saved: file="%s"', style_path)
    done += 1
    progress.report(done, steps, "style analysis")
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
        return analyze_image(Path(args.project_root), args.account, config.validate_season(args.season), args.force)
    except (ConfigError, llm_tools.LlmError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
