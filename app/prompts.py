"""Workflow 5 - generate prompts (docs/PLAN-3.md).

One LLM call per episode turns insights/episodes/character/style into a
reviewable prompt file (prompt/<season>-<episode>.txt) describing 3-5 internal
sequences. Deterministic header with a sha256 self-check line; prompts
reference the character via the literal `@character` token (PLAN-4 r2v
ref_name). Idempotent: existing files skipped unless --force; --dry-run prints
without writing. Run: `python -m app.prompts` or `socials prompts`.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import re
from pathlib import Path
from typing import Any

from app import config
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, season_dirs, timecode
from app.logger import log

PROMPT_SYSTEM = (
    "You are a short-form music video director. Reply with strict JSON only."
    ' Schema: {"sequences": [{"start": <seconds>, "end": <seconds>,'
    ' "prompt": "<text>"}, ...]} with 3-5 sequences covering the episode'
    " span without gaps or overlap. Sequence prompts describe camera, action,"
    " lighting, and sync with the music energy. When the character appears,"
    " refer to them with the literal token @character and nothing else."
)
MIN_SEQUENCES = 3
MAX_SEQUENCES = 5
BODY_SEP = "-----8<-----\n"
SHA_PREFIX = "sha256:"
TIMECODE_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})(?:\.(\d{2}))?$")
HEADER_KEYS = ("account", "season", "episode", "source", "span", "duration", "provider")


def parse_timecode_seconds(tc: str) -> float:
    """Parse an HHMMSS[.cc] timecode string into absolute seconds."""
    match = TIMECODE_RE.match(tc)
    if not match:
        msg = f"invalid timecode '{tc}': expected HHMMSS or HHMMSS.cc"
        raise ValueError(msg)
    hours, minutes, seconds = (int(part) for part in match.groups()[:3])
    centis = int(match.group(4)) if match.group(4) else 0
    return hours * 3600 + minutes * 60 + seconds + centis / 100.0


def validate_sequences(data: Any, start: float, end: float) -> list[dict[str, Any]]:
    """Validate {sequences: [{start, end, prompt}]} inside the episode span.

    Raises ValueError with a clear reason; chat_json retries on failure.
    """
    if not isinstance(data, dict) or not isinstance(data.get("sequences"), list):
        msg = 'expected {"sequences": [...]} object'
        raise ValueError(msg)
    sequences = data["sequences"]
    if not MIN_SEQUENCES <= len(sequences) <= MAX_SEQUENCES:
        msg = f"expected {MIN_SEQUENCES}-{MAX_SEQUENCES} sequences, got {len(sequences)}"
        raise ValueError(msg)
    parsed: list[dict[str, Any]] = []
    spans: list[tuple[float, float]] = []
    for item in sequences:
        if not isinstance(item, dict):
            msg = "sequence entries must be objects"
            raise ValueError(msg)
        item_start, item_end = item.get("start"), item.get("end")
        if not isinstance(item_start, (int, float)) or not isinstance(item_end, (int, float)):
            msg = "sequences need numeric start/end (absolute seconds)"
            raise ValueError(msg)
        item_start, item_end = float(item_start), float(item_end)
        if item_start < start - 0.25 or item_end > end + 0.25:
            msg = f"sequence [{item_start}, {item_end}] outside episode span [{start}, {end}]"
            raise ValueError(msg)
        item_start = min(max(item_start, start), end)
        item_end = min(max(item_end, start), end)
        if item_end <= item_start:
            msg = f"sequence [{item_start}, {item_end}] has non-positive length"
            raise ValueError(msg)
        text = item.get("prompt")
        if not isinstance(text, str) or not text.strip():
            msg = "sequences need a non-empty 'prompt' string"
            raise ValueError(msg)
        parsed.append({"start": item_start, "end": item_end, "prompt": text.strip()})
        spans.append((item_start, item_end))
    if any(a[1] > b[0] + 0.001 for a, b in itertools.pairwise(spans)):
        msg = "sequences overlap or are unordered"
        raise ValueError(msg)
    return parsed


def extract_lyric_hints(
    aligned: dict[str, Any], start: float, end: float
) -> list[tuple[float, float, str]]:
    """Lyric chunks overlapping [start, end] from aligned-lyrics timestamps.

    Tolerant of timestamp entry shapes ([start, end, text]) and ({start, end,
    text}); returns nothing when the file carries no usable timestamps.
    """
    hints: list[tuple[float, float, str]] = []
    for entry in aligned.get("timestamps") or []:
        if isinstance(entry, (list, tuple)) and len(entry) >= 3 and entry[0] <= entry[1]:
            chunk_start, chunk_end, text = float(entry[0]), float(entry[1]), str(entry[2])
        elif isinstance(entry, dict):
            chunk_start = float(entry.get("start", -1.0))
            chunk_end = float(entry.get("end", -1.0))
            text = str(entry.get("text", "") or entry.get("word", ""))
        else:
            continue
        if chunk_start >= start and chunk_end <= end and text.strip():
            hints.append((chunk_start, chunk_end, text.strip()))
    return hints


def render_body(sequences: list[dict[str, Any]], hints: list[tuple[float, float, str]]) -> str:
    """Deterministic prompt body: sequence blocks + optional lyric-hint section."""
    lines: list[str] = []
    for item in sequences:
        tc = f"{timecode(item['start'])}-{timecode(item['end'])}"
        lines.append(f"[{tc}] {item['prompt']}")
    if hints:
        lines.append("")
        lines.append("Lyric cues (lip-sync/visual hints, use where they fit):")
        for chunk_start, _, text in hints:
            lines.append(f"  ({timecode(chunk_start)}) {text}")
    return "\n".join(lines) + "\n"


def render_prompt(
    account: str,
    season: str,
    episode: str,
    source_file: str,
    start: float,
    end: float,
    cfg: Any,
    sequences: list[dict[str, Any]],
    hints: list[tuple[float, float, str]],
) -> str:
    """Full prompt file: header, separator, body, sha256 self-check line."""
    body = render_body(sequences, hints)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    header = [
        "account: " + account,
        "season: " + season,
        "episode: " + episode,
        f"source: {source_file}",
        f"span: {timecode(start)}-{timecode(end)}",
        f"duration: {end - start:.1f}s",
        f"provider: {cfg.provider}",
        f"model: {cfg.provider_model}",
        f"{SHA_PREFIX} {digest}",
    ]
    return "\n".join(header) + "\n" + BODY_SEP + body


def prompt_body_text(path: Path) -> str:
    """Body of a saved prompt file (what the video model consumes)."""
    return split_prompt(path.read_text(encoding="utf-8"))[1].strip()


def split_prompt(text: str) -> tuple[dict[str, str], str]:
    """Split a prompt file back into header fields and body (PLAN-4 consumer)."""
    if BODY_SEP not in text:
        msg = f"prompt file has no body separator ({BODY_SEP.strip()!r})"
        raise ValueError(msg)
    head, _, body = text.partition(BODY_SEP)
    header: dict[str, str] = {}
    for line in head.strip().splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        header[key.strip()] = value.strip()
    return header, body


def verify_prompt(text: str) -> dict[str, str]:
    """Verify the sha256 self-check line and return the parsed header."""
    header, body = split_prompt(text)
    missing = [key for key in HEADER_KEYS if key not in header]
    if missing:
        msg = f"prompt header missing keys: {', '.join(missing)}"
        raise ValueError(msg)
    recorded = header.get("sha256", "")
    if not recorded:
        msg = "prompt header missing 'sha256' self-check line"
        raise ValueError(msg)
    actual = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if recorded != actual:
        msg = (
            f"prompt sha256 mismatch: header says {recorded[:12]}...,"
            f" body hashes to {actual[:12]}..."
        )
        raise ValueError(msg)
    return header


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        log.warning("%s: invalid JSON (%s); treating as absent", path.name, exc)
        return None


def _build_user_prompt(
    cfg: Any,
    insights: dict[str, Any],
    episode: dict[str, Any],
    character: dict[str, Any],
    style: dict[str, Any] | None,
    hints: list[tuple[float, float, str]],
) -> str:
    parts = [
        f"Season theme: {cfg.theme or '(none given)'}",
        f"Song: {cfg.song}. Insights: {json.dumps(insights)}",
        (
            f"Episode {episode['id']} covers [{episode['start']}, {episode['end']}] seconds"
            f" of the song."
        ),
        f"Series bible: {json.dumps(character)}",
        "Reference the character in sequence prompts ONLY via the literal token @character.",
    ]
    if style:
        parts.append(f"Visual style to keep consistent: {json.dumps(style)}")
    if hints:
        cue_lines = [f"  ({item[0]:.1f}s) {item[2]}" for item in hints]
        parts.append(
            "Aligned lyrics overlapping this episode (optional lip-sync cues):\n"
            + "\n".join(cue_lines)
        )
    parts.append(
        f"Write {MIN_SEQUENCES}-{MAX_SEQUENCES} sequences with absolute second timecodes"
        f" inside [{episode['start']}, {episode['end']}]. Each prompt: camera, action,"
        " lighting, music-energy sync. Unique engaging visual narrative;"
        " character need not appear in every sequence. JSON only."
    )
    return "\n".join(parts)


def _prompt_for_episode(
    cfg: Any,
    llm: Any,
    insights: dict[str, Any],
    character: dict[str, Any],
    style: dict[str, Any] | None,
    aligned: dict[str, Any] | None,
    episode: dict[str, Any],
    capture: Path | None = None,
) -> str:
    start, end = float(episode["start"]), float(episode["end"])
    hints = extract_lyric_hints(aligned, start, end) if aligned else []
    prompt = _build_user_prompt(cfg, insights, episode, character, style, hints)
    sequences = llm_tools.chat_json(
        llm,
        PROMPT_SYSTEM,
        prompt,
        validate=lambda data: validate_sequences(data, start, end),
        capture=capture,
    )
    return render_prompt(
        cfg.account,
        cfg.season,
        episode["id"],
        episode.get("file", ""),
        start,
        end,
        cfg,
        sequences,
        hints,
    )


def prompts(root: Path, account: str, season: str, force: bool, dry_run: bool) -> int:
    cfg = load_season_config(root, account, config.validate_season(season))
    dirs = season_dirs(root, account, cfg.season)
    episodes_path = dirs["analysis"] / "episodes.json"
    episodes_data = config.load_json(episodes_path)
    episodes = episodes_data.get("episodes")
    if not isinstance(episodes, list) or not episodes:
        msg = f"{episodes_path}: no episodes listed (run analyze first)"
        raise ConfigError(msg)
    insights = _load_optional_json(dirs["analysis"] / "insights.json") or {
        "genre": "unknown",
        "mood": "unknown",
    }
    character = _load_optional_json(dirs["image_analysis"] / "character.json")
    if character is None:
        msg = f"no character.json in {dirs['image_analysis']}; run socials image first"
        raise ConfigError(msg)
    style = _load_optional_json(dirs["image_analysis"] / "style.json")
    song_stem = Path(cfg.song_file).stem if cfg.song_file else "song"
    aligned = _load_optional_json(dirs["asr"] / f"{song_stem}-lyrics-aligned.json")

    project = config.load_project_config(root)
    failures = 0
    for episode in episodes:
        try:
            episode_id = config.validate_episode(str(episode.get("id", "")))
            out = dirs["prompt"] / f"{cfg.season}-{episode_id}.txt"
            if out.is_file() and not force and not dry_run:
                log.info("skip existing %s (--force to redo)", out.name)
                continue
            text = _prompt_for_episode(
                cfg,
                project.llm,
                insights,
                character,
                style,
                aligned,
                episode,
                capture=dirs["prompt"],
            )
        except (llm_tools.LlmError, ConfigError, KeyError, ValueError) as exc:
            failures += 1
            label = episode.get("id", "?") if isinstance(episode, dict) else "?"
            log.error("episode %s: %s", label, exc)
            continue
        if dry_run:
            log.info("=== %s ===\n%s", out.name, text)
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        log.info("prompt: %s", out)
    if failures:
        msg = f"{failures} episode prompt(s) failed"
        log.error(msg)
        return 1
    log.info("prompts complete for %s/%s (%d episodes)", account, season, len(episodes))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials prompts", description="Generate episode prompts")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--force", action="store_true", help="regenerate existing prompt files")
    parser.add_argument(
        "--dry-run", action="store_true", help="log rendered prompts to stdout, write nothing"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return prompts(
            Path(args.project_root),
            args.account,
            args.season,
            bool(args.force),
            bool(args.dry_run),
        )
    except (ConfigError, llm_tools.LlmError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
