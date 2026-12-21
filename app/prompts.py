"""Workflow 5 - generate prompts (docs/PLAN-3.md).

One LLM call per episode turns insights/episodes/character/style into a
reviewable prompt file (prompt/<season>-<episode>.txt) describing 3-5 internal
sequences. Deterministic header with a sha256 self-check line; prompts
reference the character via the literal `@character` token (PLAN-4 r2v
ref_name), and - when ref audio is enabled - the song segment via the
literal `@sound` token (v7 audio_references ref_name). Idempotent: existing
files skipped unless --force; --dry-run prints without writing. Run:
`python -m app.prompts` or `socials prompts`.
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
from app.madmom import MADMOM_PATH
from app.madmom import load_artifact as _madmom_load

PROMPT_SYSTEM = (
    "You are a short-form music video director. Reply with strict JSON only."
    ' Schema: {"sequences": [{"start": <seconds>, "end": <seconds>,'
    ' "prompt": "<text>"}, ...]} with 3-5 sequences covering the episode'
    " span without gaps or overlap. Each episode is rendered as its own"
    " silent video clip: ALL timecodes are relative to the clip start,"
    " 00:00.00 is the first frame, and timecodes run from 0 up to the"
    " episode duration - never song-absolute times. Sequence prompts"
    " describe camera, action, lighting, and sync with the music energy."
    " When the character appears, refer to them with the literal token"
    " @character and nothing else. The user prompt may include lyric cues;"
    " when present, use them three ways: (1) as clues for imagery and story"
    " beats, (2) for lip-sync - the character mouths those exact words at"
    " those timecodes, (3) as diegetic text placed somewhere in the frame"
    " (graffiti, a sign, writing on a surface, subtitles - be creative, not"
    " always a literal caption)."
)
SEASON_SUMMARY_SYSTEM = (
    "You are a music video series producer. Condense the song analysis into a"
    " season series bible. Reply with strict JSON only."
    ' Schema: {"synopsis": "<the narrative arc of the season in 2-3 sentences>",'
    ' "visual_direction": "<consistent look/mood/palette for the whole season>",'
    ' "motifs": ["<recurring visual motifs>", ...]}.'
)
EPISODE_SUMMARY_SYSTEM = (
    "You are a music video storyboard editor. Summarize one episode within the"
    " season arc. Reply with strict JSON only."
    ' Schema: {"summary": "<what this episode shows, 2-3 sentences>",'
    ' "beats": ["<key visual beat>", ...]} aligned to the song section.'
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
    aligned: dict[str, Any], start: float, end: float, offset: float = 0.0
) -> list[tuple[float, float, str]]:
    """Lyric chunks overlapping [start, end] from aligned-lyrics timestamps.

    Tolerant of timestamp entry shapes ([start, end, text]) and ({start, end,
    text}); returns nothing when the file carries no usable timestamps. When
    *offset* is given it is subtracted from the returned timestamps, mapping
    song-absolute times to clip-relative times (episode start -> 0).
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
        if chunk_start < end and chunk_end > start and text.strip():
            hints.append((chunk_start - offset, chunk_end - offset, text.strip()))
    return hints


def render_body(sequences: list[dict[str, Any]], hints: list[tuple[float, float, str]]) -> str:
    """Deterministic prompt body: sequence blocks + optional lyric-hint section."""
    lines: list[str] = []
    for item in sequences:
        tc = f"{timecode(item['start'])}-{timecode(item['end'])}"
        lines.append(f"[{tc}] {item['prompt']}")
    if hints:
        lines.append("")
        lines.append(
            "Lyric cues (clip-relative timecodes, 00:00.00 = first frame) -"
            " use each as a story clue, for lip-sync at that moment, and"
            " placed as on-screen text somewhere in the scene (graffiti,"
            " sign, caption...):"
        )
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
    ref_audio: bool = False,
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


def _string_list(data: dict[str, Any], key: str) -> list[str]:
    """Validate a non-empty list of non-empty strings under *key*."""
    values = data.get(key)
    if (
        not isinstance(values, list)
        or not values
        or not all(isinstance(v, str) and v.strip() for v in values)
    ):
        msg = f"'{key}' must be a non-empty list of strings"
        raise ValueError(msg)
    return [str(v).strip() for v in values]


def validate_season_summary(data: Any) -> dict[str, Any]:
    """Validate the LLM season-bible JSON; chat_json retries on failure."""
    if not isinstance(data, dict):
        msg = "season summary must be a JSON object"
        raise ValueError(msg)
    for key in ("synopsis", "visual_direction"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            msg = f"season summary missing string field '{key}'"
            raise ValueError(msg)
    _string_list(data, "motifs")
    return data


def validate_episode_summary(data: Any) -> dict[str, Any]:
    """Validate the LLM episode-summary JSON; chat_json retries on failure."""
    if not isinstance(data, dict):
        msg = "episode summary must be a JSON object"
        raise ValueError(msg)
    value = data.get("summary")
    if not isinstance(value, str) or not value.strip():
        msg = "episode summary missing string field 'summary'"
        raise ValueError(msg)
    _string_list(data, "beats")
    return data


def _season_summary(
    cfg: Any,
    llm: Any,
    insights: dict[str, Any],
    character: dict[str, Any],
    style: dict[str, Any] | None,
    prompt_dir: Path,
    force: bool,
) -> dict[str, Any]:
    """Season series bible: cached JSON, one LLM call when absent or forced."""
    out = prompt_dir / f"{cfg.season}-summary.json"
    if out.is_file() and not force:
        cached = _load_optional_json(out)
        if cached:
            log.info('reuse file="%s" (--force to redo)', out.name)
            return cached
    parts = [
        f"Season theme: {cfg.theme or '(none given)'}",
        f"Song analysis: {json.dumps(insights)}",
        f"Character bible: {json.dumps(character)}",
    ]
    if style:
        parts.append(f"Visual style: {json.dumps(style)}")
    parts.append(
        "Write the season synopsis, the consistent visual direction, and the"
        " recurring motifs. JSON only."
    )
    data = llm_tools.chat_json(
        llm, SEASON_SUMMARY_SYSTEM, "\n".join(parts), validate=validate_season_summary
    )
    config.save_json(out, data)
    log.info(
        "season summary: '%s'",
        str(data.get("synopsis", ""))[:120],
    )
    return data


def _episode_summary(
    cfg: Any,
    llm: Any,
    season_summary: dict[str, Any],
    insights: dict[str, Any],
    character: dict[str, Any],
    episode: dict[str, Any],
    hints: list[tuple[float, float, str]],
    prompt_dir: Path,
    force: bool,
) -> dict[str, Any]:
    """Per-episode summary within the season arc: cached JSON, LLM when needed."""
    out = prompt_dir / f"{cfg.season}-{episode['id']}-summary.json"
    if out.is_file() and not force:
        cached = _load_optional_json(out)
        if cached:
            log.info('reuse file="%s" (--force to redo)', out.name)
            return cached
    parts = [
        f"Season bible: {json.dumps(season_summary)}",
        f"Song analysis: {json.dumps(insights)}",
        f"Episode {episode['id']} covers [{episode['start']}, {episode['end']}] seconds.",
        f"Character bible: {json.dumps(character)}",
    ]
    if hints:
        cue_lines = [f"  ({item[0]:.1f}s) {item[2]}" for item in hints]
        parts.append("Aligned lyrics in this span:\n" + "\n".join(cue_lines))
    parts.append(
        "Summarize what this episode shows within the season arc, with the"
        " key visual beats in song order. JSON only."
    )
    data = llm_tools.chat_json(
        llm, EPISODE_SUMMARY_SYSTEM, "\n".join(parts), validate=validate_episode_summary
    )
    config.save_json(out, data)
    log.info(
        "episode id=%s summary='%s'",
        episode["id"],
        str(data.get("summary", ""))[:120],
    )
    return data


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


def _merge_word_timestamps(
    entries: list[Any], max_gap: float = 1.5, max_words: int = 10
) -> list[tuple[float, float, str]]:
    """Collapse word-level timestamps into phrase-level lines.

    Unaligned qwen3-asr output has one timestamp per word; one-word lyric cues
    are noise. Join consecutive words that follow within `max_gap` seconds and
    end a phrase after `max_words` words.
    """
    words: list[tuple[float, float, str]] = []
    for entry in entries:
        if isinstance(entry, (list, tuple)) and len(entry) >= 3 and entry[0] <= entry[1]:
            words.append((float(entry[0]), float(entry[1]), str(entry[2])))
        elif isinstance(entry, dict):
            words.append(
                (
                    float(entry.get("start", -1.0)),
                    float(entry.get("end", -1.0)),
                    str(entry.get("text", "") or entry.get("word", "")),
                )
            )
    phrases: list[tuple[float, float, str]] = []
    group: list[tuple[float, float, str]] = []
    for word in words:
        if group and (word[0] - group[-1][1] > max_gap or len(group) >= max_words):
            phrases.append(_join_phrase(group))
            group = []
        group.append(word)
    if group:
        phrases.append(_join_phrase(group))
    return phrases


def _join_phrase(group: list[tuple[float, float, str]]) -> tuple[float, float, str]:
    start, end = group[0][0], group[-1][1]
    text = " ".join(text.strip() for _, _, text in group).strip()
    return (start, max(end, start), text)


def _build_user_prompt(
    cfg: Any,
    insights: dict[str, Any],
    episode: dict[str, Any],
    character: dict[str, Any],
    style: dict[str, Any] | None,
    hints: list[tuple[float, float, str]],
    season_summary: dict[str, Any],
    episode_summary: dict[str, Any],
    ref_audio: bool = False,
) -> str:
    parts = [
        f"Season theme: {cfg.theme or '(none given)'}",
        f"Song: {cfg.song}. Insights: {json.dumps(insights)}",
        f"Season bible: {json.dumps(season_summary)}",
        (
            f"Episode {episode['id']} is song seconds [{episode['start']}, {episode['end']}]"
            " but the video clip is standalone: its own timeline runs 0 to"
            f" {float(episode['end']) - float(episode['start']):.2f} seconds."
        ),
        f"Episode summary: {json.dumps(episode_summary)}",
        f"Series bible: {json.dumps(character)}",
        "Reference the character in sequence prompts ONLY via the literal token @character.",
    ]
    if ref_audio:
        parts.append(
            "This clip is generated with the song segment attached as a"
            " reference audio named @sound (the original song audio for"
            " this exact span). When it helps - choreography, lip-sync,"
            " beat/drop sync, scene energy - reference the sound in the"
            " sequence prompts ONLY via the literal token @sound; never"
            " narrate it as a separate uploaded track or a source of"
            " dialogue text."
        )
    if style:
        parts.append(f"Visual style to keep consistent: {json.dumps(style)}")
    if hints:
        cue_lines = [f"  ({timecode(item[0])}) {item[2]}" for item in hints]
        parts.append(
            "Lyrics overlapping this episode, with clip-relative timecodes"
            " (0 = clip start).\n"
            "Use every cue in three ways:\n"
            " 1. as clues for imagery and story beats that fit the words;\n"
            " 2. lip-sync: @character mouths those exact words at those times;\n"
            " 3. placement: put the phrase somewhere in the scene as on-screen"
            " diegetic text (graffiti on a wall, a sign, text on an object) -"
            " creative, not only literal captions.\n" + "\n".join(cue_lines)
        )
    duration = float(episode["end"]) - float(episode["start"])
    parts.append(
        f"Write {MIN_SEQUENCES}-{MAX_SEQUENCES} sequences with clip-relative"
        f" second timecodes inside [0, {duration:.2f}]"
        " (0 = the clip's first frame). Each prompt: camera, action,"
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
    season_summary: dict[str, Any],
    episode_summary: dict[str, Any],
    capture: Path | None = None,
    ref_audio: bool = False,
) -> str:
    start, end = float(episode["start"]), float(episode["end"])
    # song span for overlap filtering; emitted timestamps are clip-relative
    hints = extract_lyric_hints(aligned, start, end, offset=start) if aligned else []
    prompt = _build_user_prompt(
        cfg,
        insights,
        episode,
        character,
        style,
        hints,
        season_summary,
        episode_summary,
        ref_audio=ref_audio,
    )
    sequences = llm_tools.chat_json(
        llm,
        PROMPT_SYSTEM,
        prompt,
        # each clip has its own timeline: validate [0, duration]
        validate=lambda data: validate_sequences(data, 0.0, end - start),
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
        ref_audio=ref_audio,
    )


def prompts(
    root: Path,
    account: str,
    season: str,
    force: bool,
    dry_run: bool,
    ref_audio: bool | None = None,
) -> int:
    cfg = load_season_config(root, account, config.validate_season(season))
    # CLI flag wins over the season config; with neither, ref audio stays off
    ref_audio_on: bool = cfg.ref_audio if ref_audio is None else ref_audio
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
    # merge deterministic beat/drop telemetry from the `socials madmom`
    # artifact when it exists; without it the LLM-only insights stand
    madmom_data = _madmom_load(dirs["analysis"] / MADMOM_PATH)
    if madmom_data:
        insights["beat_grid"] = {
            "bpm": madmom_data.get("bpm"),
            "time_signature": madmom_data.get("time_signature"),
            "beats_per_bar": madmom_data.get("beats_per_bar"),
            "bar_length_sec": madmom_data.get("bar_length_sec"),
            "num_beats": len(madmom_data.get("beats") or []),
            "drop_time_sec": madmom_data.get("drop_time_sec"),
            "drop_strength": madmom_data.get("drop_strength"),
            "source": "deterministic madmom analysis (beat/downbeat tracking)",
        }
        log.info(
            "madmom: bpm=%s drop=%s merged into prompt insights",
            madmom_data.get("bpm"),
            madmom_data.get("drop_time_sec"),
        )
    character = _load_optional_json(dirs["image_analysis"] / "character.json")
    if character is None:
        msg = f"no character.json in {dirs['image_analysis']}; run socials image first"
        raise ConfigError(msg)
    style = _load_optional_json(dirs["image_analysis"] / "style.json")
    song_stem = Path(cfg.song_file).stem if cfg.song_file else "song"
    # prefer word-aligned lyrics; fall back to plain qwen3-asr output
    lyrics_path = dirs["asr"] / f"{song_stem}-lyrics-aligned.json"
    aligned = _load_optional_json(lyrics_path)
    if aligned is None:
        raw = _load_optional_json(dirs["asr"] / f"{song_stem}-lyrics.json")
        if raw is not None:
            aligned = {"timestamps": _merge_word_timestamps(raw.get("timestamps") or [])}
            log.info('lyrics: file="%s-lyrics.json" (unaligned; word timing merged)', song_stem)
    else:
        log.info('lyrics: file="%s"', lyrics_path.name)

    project = config.load_project_config(root)
    prompt_dir = dirs["prompt"]
    season_summary = _season_summary(
        cfg, project.llm, insights, character, style, prompt_dir, force
    )
    failures = 0
    for episode in episodes:
        try:
            episode_id = config.validate_episode(str(episode.get("id", "")))
            out = prompt_dir / f"{cfg.season}-{episode_id}.txt"
            if out.is_file() and not force and not dry_run:
                log.info('skip existing file="%s" (--force to redo)', out.name)
                continue
            start, end = float(episode["start"]), float(episode["end"])
            hints = extract_lyric_hints(aligned, start, end) if aligned else []
            episode_summary = _episode_summary(
                cfg,
                project.llm,
                season_summary,
                insights,
                character,
                episode,
                hints,
                prompt_dir,
                force,
            )
            text = _prompt_for_episode(
                cfg,
                project.llm,
                insights,
                character,
                style,
                aligned,
                episode,
                season_summary,
                episode_summary,
                capture=prompt_dir,
                ref_audio=ref_audio_on,
            )
        except (llm_tools.LlmError, ConfigError, KeyError, ValueError) as exc:
            failures += 1
            label = episode.get("id", "?") if isinstance(episode, dict) else "?"
            log.error("episode %s: %s", label, exc)
            continue
        if dry_run:
            log.info('=== "%s" ===\n%s', out.name, text)
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        log.info('prompt saved: file="%s"', out)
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
        "--ref-audio",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "write prompts that reference the attached song segment as @sound"
            " (default: season config)"
        ),
    )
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
            ref_audio=args.ref_audio,
        )
    except (ConfigError, llm_tools.LlmError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
