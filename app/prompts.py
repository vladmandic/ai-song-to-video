"""Workflow 5 - generate prompts (docs/PLAN-3.md).

Final stage of the prompt pipeline: one LLM director call per episode turns
the guides-workflow artifacts (season bible + per-episode guidelines, see
app/guides.py) plus insights/character/style into a reviewable prompt file
(prompt/<season>-<episode>.txt) describing one internal sequence per camera
cut. The per-episode tweak values (on-screen-text share, camera cuts,
character presence) are baked into each guideline JSON by the guides
workflow and read verbatim here. Deterministic header with a sha256
self-check line; prompts reference the character via the literal
`@character` token (PLAN-4 r2v ref_name), and - when ref audio is enabled -
the song segment via the literal `@sound` token. Idempotent: existing
files skipped unless --force; --dry-run prints without writing. Run:
`python -m app.prompts` or `socials prompts`.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app import config, progress, tela
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, season_dirs, timecode
from app.logger import log
from app.madmom import MADMOM_PATH
from app.madmom import load_fresh_artifact as _madmom_load
from app.video import parse_episodes_filter

PROMPT_SYSTEM = (
    "You are a short-form music video director. Reply with strict JSON only."
    ' Schema: {"sequences": [{"start": <seconds>, "end": <seconds>,'
    ' "prompt": "<text>"}, ...], "lyrics": ["lip-sync" | "imagery" |'
    ' "on-screen text" | "skip", ...]} covering the episode span without'
    " gaps or overlap - one sequence per camera cut, at the sequence count"
    " the user prompt asks for. The 'lyrics' array"
    " answers the numbered lyric cues in the user prompt: one entry per cue,"
    " in the order given, assigning a single use you decided yourself - the"
    " video model then executes exactly those assignments and nothing else."
    " Bake imagery decisions into the sequence prompts; lip-sync and"
    " on-screen-text cues are executed from the assignments. Omit 'lyrics'"
    " entirely when the user prompt lists no cues. Each episode is rendered"
    " as its own silent video clip: ALL timecodes are relative to the clip"
    " start, 00:00.00 is the first frame, and timecodes run from 0 up to the"
    " episode duration - never song-absolute times. Sequence prompts"
    " describe camera, action, lighting, and sync with the music energy."
    " When the character appears, refer to them with the literal token"
    " @character and nothing else."
)
# fixed editorial rules injected into every episode-plan call: variety first,
# the character most (not all) of the time, lip-sync only when the character
# faces the camera, on-screen text sparingly (plus a deterministic quota
# enforced in validate_prompt_plan)
DIRECTOR_DIRECTIVES = (
    "Editorial rules (fixed - vary the treatment so the episode feels "
    "natural, never forced):\n"
    " 1. Most sequences feature @character, but not all: keep at least one "
    "sequence without the character - scenery, objects, light, the world "
    "itself - so the clip breathes.\n"
    " 2. Use lip-sync ONLY for cues where the character faces the camera and "
    "sings into it; lip-syncing a back-of-head or side shot forces the "
    "video model to refocus too hard. When unsure between lip-sync and "
    "another use, choose imagery.\n"
    " 3. On-screen text is spent, not hoarded: when the budget allows text, "
    "spend every allowed cue on the moments that carry the story - never "
    "answer the cue list with mostly imagery or skips and a token one or two "
    "text picks. If text is forbidden on this episode, say so in the other "
    "uses instead.\n"
    " 4. Do not repeat the same staging device twice inside one episode "
    "(two text reveals, two lip-sync breaks, two mirror gags...); prefer a "
    "different device for the second occurrence.\n"
    " 5. On-screen text runs on two independent channels with separate "
    "budgets: lyrics text renders ONLY the decided lyric-cue phrases (the "
    "'on-screen text' picks), while narrative captions are story narration "
    "quoted in the sequence prompts themselves, capped by the narrative "
    "budget stated in this prompt. Never spend one channel's budget on the "
    "other's text."
)
SEASON_SUMMARY_SYSTEM = (
    "You are a music video series producer. Condense the song analysis into a"
    " season series bible. Reply with strict JSON only."
    ' Schema: {"synopsis": "<the narrative arc of the season in 2-3 sentences>",'
    ' "visual_direction": "<consistent look/mood/palette for the whole season>",'
    ' "motifs": ["<recurring visual motifs>", ...],'
    ' "arc": [{"episode": 1, "state": "<where the story stands AFTER this'
    ' episode: one concrete change from the previous state>"}, ...] with exactly'
    " one entry per episode (episode numbers 1..N); the final entry resolves"
    " the season.}"
)
EPISODE_SUMMARY_SYSTEM = (
    "You are a music video storyboard editor. Summarize ONE episode of the"
    " season. The episode is short (tens of seconds). Reply with strict JSON"
    " only."
    ' Schema: {"summary": "<what this episode shows and how the season state'
    ' differs at its end, 2-3 sentences>",'
    ' "beats": ["<song section, clip-relative time M.S-S.Ss, then the beat>",'
    " ...]} covering the episode in song order."
    " Write the summary as standalone episode content: never open with a"
    " handoff preamble ('Picking up ...', 'N seconds after ...', 'This"
    " episode advances ...') - the previous-episode context below shapes WHAT"
    " happens, not how the sentences are phrased, and never restate the whole"
    " season or re-establish the world. Every beat carries the episode's OWN"
    " timeline: the clip runs 0 to its duration, NOT absolute song time."
)
LYRIC_USES = ("lip-sync", "imagery", "on-screen text", "skip")
# framing injected wherever the season's prompt_hints appear: a bare
# "Prompt hints: ..." label alone is metadata the model can skip, so every
# call states that they are binding creative direction
HINTS_DIRECTIVE = (
    "Creative direction (binding): the season's prompt hints below are the"
    " author's standing direction for this production. Shape the synopsis,"
    " motifs, beats and sequences around them - each hint must visibly"
    " influence the result, not just appear in the input. Where a hint"
    " conflicts with the song analysis or the editorial rules, follow the"
    " hint and adapt the treatment around it."
)
type _WordTiming = tuple[float, float, str]
# fallback text shares for callers that do not specify one; each run samples
# the real per-episode shares from the season's text_share / narrative_share
# ranges
DEFAULT_TEXT_SHARE_PCT = 33
DEFAULT_NARRATIVE_SHARE_PCT = 33
# a caption is a quoted phrase of >= 3 words: beats and sequence prompts use
# quotes for the text they want rendered in-frame (song titles and single
# words do not count)
CAPTION_RE = re.compile(r"'([^']+)'|\"([^\"]+)\"")
BODY_SEP = "-----8<-----\n"
SHA_PREFIX = "sha256:"
TIMECODE_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})(?:\.(\d{2}))?$")
HEADER_KEYS = ("account", "season", "episode", "source", "span", "duration", "provider")


def _system_prompt(base: str, cfg: Any) -> str:
    """Append the season's system instructions to a prompts-workflow system prompt."""
    extra = str(getattr(cfg, "system_instructions", "") or "").strip()
    return f"{base}\n\n{extra}" if extra else base


def prompt_text_field(cfg: Any, name: str) -> str:
    """Trimmed text field of the season config; empty string when absent."""
    return str(getattr(cfg, name, "") or "").strip()


def hints_directive(cfg: Any) -> list[str]:
    """Framed prompt-hints block: directive + the hints themselves, or empty.

    Shared by every LLM call that consumes cfg.prompt_hints (season bible,
    episode guideline, episode prompt plan, captions) so they all state the
    hints are binding instead of passing them as a bare label.
    """
    hints = prompt_text_field(cfg, "prompt_hints")
    if not hints:
        return []
    return [HINTS_DIRECTIVE, f"Prompt hints: {hints}"]


def is_story(cfg: Any) -> bool:
    """True when the season is a text-driven story season (docs/PLAN-9.md)."""
    return getattr(cfg, "mode", "audio") == "story"


def story_directive(cfg: Any) -> list[str]:
    """Story-mode context block shared by every LLM call in the pipeline.

    States that the season has no input song, carries the season's story tone
    when set, and translates the arc-style choice into a structural rule the
    guides/prompts calls follow. Empty for audio seasons.
    """
    if not is_story(cfg):
        return []
    parts = ["Story mode: this season has NO input song. The narrative is text-driven and the provider generates each episode's audio; do not reference a song, its sections, or lyric timing."]
    tone = prompt_text_field(cfg, "story_tone")
    if tone:
        parts.append(f"Story tone (binding): {tone}")
    if str(getattr(cfg, "arc_style", "episodic") or "episodic") == "serialized":
        parts.append("Arc style: serialized - advance the season's ongoing story and end this episode on a concrete hook the next episode resolves.")
    else:
        parts.append("Arc style: episodic - each episode is self-contained (setup, escalation, resolution) within a recurring world; no dangling hooks are required.")
    return parts


def sound_direction_note(cfg: Any) -> str:
    """Provider sound-direction note appended to the story video request.

    Story seasons keep the provider-generated audio (no 7b re-mux), so this
    is the only steering the soundtrack gets; empty when unset or audio mode.
    """
    direction = prompt_text_field(cfg, "sound_direction")
    if not direction or not is_story(cfg):
        return ""
    return f"\n\nSound direction (guide the generated audio): {direction}"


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
    if not sequences:
        msg = "expected at least one sequence (one per camera cut)"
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


def _normalize_lyric_use(entry: Any, index: int) -> str:
    """Coerce one lyrics entry to a valid LYRIC_USES value.

    Accepts both {"use": "<use>"} objects and bare strings. Raises
    ValueError naming the offending entry when it cannot be coerced.
    """
    was_object = isinstance(entry, dict)
    if was_object:
        entry = entry.get("use")
    if isinstance(entry, str) and entry.strip().lower() in LYRIC_USES:
        return entry.strip().lower()
    label = f"lyrics[{index}].use" if was_object else f"lyrics[{index}]"
    msg = f"{label} must be one of {', '.join(LYRIC_USES)} (got {entry!r})"
    raise ValueError(msg)


def validate_prompt_plan(data: Any, start: float, end: float, n_cues: int, text_share: int = DEFAULT_TEXT_SHARE_PCT, narrative_cap: int | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate an episode-plan answer: sequences + per-cue lyric assignments.

    Returns (sequences, uses); `uses` is one of LYRIC_USES per numbered cue
    and empty when no cues were provided. chat_json retries on failure.

    A near-miss lyrics array is repaired instead of rejected: entries may be
    objects or bare strings, a short answer is padded with 'skip' and an
    over-long one is truncated, so a long episode never dies on 67 exact
    list entries. Only a missing/empty or unintelligible array retries.
    """
    sequences = validate_sequences(data, start, end)
    # the narrative channel: sequence prompts carry story-caption text as
    # quoted phrases; more captioned sequences than the budget allows retries
    if narrative_cap is not None:
        captioned = sum(1 for item in sequences if count_captions(str(item["prompt"])))
        if captioned > narrative_cap:
            msg = f"{captioned} sequence prompts carry narrative captions but at most {narrative_cap} allowed; unquote the excess captions"
            raise ValueError(msg)
    if n_cues == 0:
        return sequences, []
    items = data.get("lyrics") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        msg = f"'lyrics' must list exactly {n_cues} entries, one per numbered cue"
        raise ValueError(msg)
    uses = [_normalize_lyric_use(item, index) for index, item in enumerate(items, 1)]
    if len(uses) != n_cues:
        log.warning(
            "Prompts: llm answer lyrics listed=%d cues=%d action='%s'",
            len(uses),
            n_cues,
            "truncating" if len(uses) > n_cues else "padding with 'skip'",
        )
        uses = uses[:n_cues] if len(uses) > n_cues else uses + ["skip"] * (n_cues - len(uses))
    on_screen_cap = on_screen_text_cap(n_cues, text_share)
    on_screen = sum(1 for use in uses if use == "on-screen text")
    if on_screen > on_screen_cap:
        msg = f"{on_screen} on-screen text cues chosen but at most {on_screen_cap} allowed; re-decide with more variety"
        raise ValueError(msg)
    return sequences, uses


def validate_prompt_output(
    duration: float,
    sequences: list[dict[str, Any]],
    cues: list[tuple[float, float, str]],
    lyric_uses: list[str] | None = None,
) -> list[str]:
    """Warn-only post-validation of a generated episode plan.

    `validate_prompt_plan` already rejects structural failures (bounds,
    overlap, empty prompts, text budget); this audits the slips that pass
    structural validation but still degrade the clip, and reports them as
    strings for the run log instead of failing the run:

    - the clip does not start at 0 or a cut gap opens (the director contract
      is gapless coverage),
    - the last cut ends materially away from the episode duration,
    - a decided (non-skip) lyric cue lands outside [0, duration] - spanning
      cues are already clamped into the clip by extract_lyric_hints, so this
      is a tripwire for cue-time mishaps (offset bugs, bad analysis spans).
    """
    problems: list[str] = []
    if sequences:
        if sequences[0]["start"] > 0.05:
            problems.append(f"clip starts at {sequences[0]['start']:.2f}s instead of 0")
        for first, second in itertools.pairwise(sequences):
            gap = second["start"] - first["end"]
            if gap > 0.05:
                problems.append(f"gap {first['end']:.2f}s-{second['start']:.2f}s between cuts")
        tail = duration - sequences[-1]["end"]
        if abs(tail) > 0.25:
            problems.append(f"last cut ends at {sequences[-1]['end']:.2f}s, duration is {duration:.2f}s")
    for (cue_start, _, text), use in zip(cues, lyric_uses or [], strict=False):
        if use != "skip" and (cue_start < -0.05 or cue_start > duration + 0.05):
            problems.append(f"cue '{text[:40]}' decided as {use} at {cue_start:.2f}s, outside the clip")
    return problems


def on_screen_text_cap(n_cues: int, text_share: int = DEFAULT_TEXT_SHARE_PCT) -> int:
    """Budget of on-screen-text cues: *text_share* percent of them, rounded.

    0 forbids on-screen text entirely; 100 lets every cue become text. The
    default (33%) keeps the device a spice, not a sauce, so it never
    dominates a clip.
    """
    if n_cues <= 0 or text_share <= 0:
        return 0
    return round(n_cues * text_share / 100)


def budget_line(n_cues: int, text_share: int = DEFAULT_TEXT_SHARE_PCT) -> str:
    """On-screen-text budget statement for the director prompt.

    States the configured budget as a quota the director must spend when it
    is non-zero (never a token one or two picks), or forbids text outright
    when the budget is zero.
    """
    cap = on_screen_text_cap(n_cues, text_share)
    if cap <= 0:
        return " On-screen text is forbidden on this episode: no cue may become on-screen text."
    return (
        f" On-screen text: exactly {cap} of these"
        f" {'cue' if cap == 1 else 'cues'} may become on-screen text -"
        " spend the full budget on the cues that carry the story; the rest"
        " stay audio, imagery or skipped."
    )


def count_captions(text: str) -> int:
    """Number of caption-like quoted phrases (>= 3 words) in *text*."""
    count = 0
    for match in CAPTION_RE.finditer(text):
        phrase = match.group(1) if match.group(1) is not None else match.group(2)
        if len(phrase.split()) >= 3:
            count += 1
    return count


def narrative_budget_line(n_sequences: int, narrative_share: int = DEFAULT_NARRATIVE_SHARE_PCT) -> str:
    """Narrative-caption budget statement for the director prompt.

    The narrative channel is story narration quoted in the sequence prompts
    themselves (independent of the lyrics on-screen-text channel): at most
    *narrative_share* percent of the sequences may carry caption text.
    """
    cap = round(n_sequences * narrative_share / 100)
    if cap <= 0:
        return " Narrative captions are forbidden on this episode: no quoted story narration in any sequence prompt."
    return f" Narrative captions: at most {cap} of the {n_sequences} sequence prompts may render story narration as quoted on-screen text; the rest stay wordless."


def extract_lyric_hints(aligned: dict[str, Any], start: float, end: float, offset: float = 0.0) -> list[tuple[float, float, str]]:
    """Lyric chunks overlapping [start, end] from aligned-lyrics timestamps.

    Tolerant of timestamp entry shapes ([start, end, text]) and ({start, end,
    text}); returns nothing when the file carries no usable timestamps. When
    *offset* is given it is subtracted from the returned timestamps, mapping
    song-absolute times to clip-relative times (episode start -> 0).

    Spanning cues (a phrase that starts before the episode or runs past its
    end) are clamped to the overlap with [start, end]: block-shaped ASR
    timestamps and boundary-crossing merged phrases would otherwise yield cue
    times outside the clip (-Ns) that no decided use can act on.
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
            lo = max(chunk_start, start)
            hi = min(chunk_end, end)
            hints.append((lo - offset, hi - offset, text.strip()))
    return hints


def render_body(
    sequences: list[dict[str, Any]],
    hints: list[tuple[float, float, str]],
    lyric_uses: list[str] | None = None,
) -> str:
    """Deterministic prompt body: sequence blocks + executed lyric decisions.

    With *lyric_uses* (one use per hint, from the director LLM) each cue is
    rendered as an explicit directive the video model executes verbatim;
    without it the cues fall back to the generic open-ended hint block.
    """
    lines: list[str] = []
    for item in sequences:
        tc = f"{timecode(item['start'])}-{timecode(item['end'])}"
        lines.append(f"[{tc}] {item['prompt']}")
    if hints and lyric_uses and len(lyric_uses) == len(hints):
        groups: dict[str, list[str]] = {use: [] for use in LYRIC_USES if use != "skip"}
        for (chunk_start, _, text), use in zip(hints, lyric_uses, strict=True):
            if use != "skip":
                groups[use].append(f"  ({timecode(chunk_start)}) {text}")

        def emit(header: str, key: str) -> None:
            if groups[key]:
                lines.append("")
                lines.append(header)
                lines.extend(groups[key])

        emit(
            "LIP-SYNC (decided - execute exactly): @character mouths these exact words at these clip-relative times (00:00.00 = first frame); follow @vocals when attached:",
            "lip-sync",
        )
        emit(
            "ON-SCREEN TEXT (decided - execute exactly): render these phrases as diegetic text in the frame near these times - a sign, graffiti, text on an object, never a plain subtitle bar:",
            "on-screen text",
        )
        emit(
            "IMAGERY CUES (decided): already folded into the sequence prompts above; near these times let the scene design echo the words metaphorically (no visible text, no lip-sync):",
            "imagery",
        )
    elif hints:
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
    lyric_uses: list[str] | None = None,
) -> str:
    """Full prompt file: header, separator, body, sha256 self-check line."""
    body = render_body(sequences, hints, lyric_uses)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    header = [
        "account: " + account,
        "season: " + season,
        "episode: " + episode,
        f"source: {source_file}",
        f"span: {timecode(start)}-{timecode(end)}",
        f"duration: {end - start:.1f}s",
        # the renderer this season actually uses: a local season never touches
        # the provider API, so naming its (inert) provider would describe a
        # pipeline the model never sees
        f"provider: {tela.effective_provider(cfg)}",
        f"model: {tela.effective_model(cfg)}",
        f"{SHA_PREFIX} {digest}",
    ]
    return "\n".join(header) + "\n" + BODY_SEP + body


def _string_list(data: dict[str, Any], key: str) -> list[str]:
    """Validate a non-empty list of non-empty strings under *key*."""
    values = data.get(key)
    if not isinstance(values, list) or not values or not all(isinstance(v, str) and v.strip() for v in values):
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


def validate_episode_summary(data: Any, narrative_share: int | None = None) -> dict[str, Any]:
    """Validate the LLM episode-summary JSON; chat_json retries on failure.

    With *narrative_share* set, beats carrying caption-like quoted phrases
    are budgeted: more than that percent of the beats quoted means a retry -
    the storyboard editor's own narrative-caption budget (the lyrics channel
    is decided later, at the prompts stage).
    """
    if not isinstance(data, dict):
        msg = "episode summary must be a JSON object"
        raise ValueError(msg)
    value = data.get("summary")
    if not isinstance(value, str) or not value.strip():
        msg = "episode summary missing string field 'summary'"
        raise ValueError(msg)
    beats = _string_list(data, "beats")
    if narrative_share is not None:
        cap = round(len(beats) * narrative_share / 100)
        quoted = sum(1 for beat in beats if count_captions(beat))
        if quoted > cap:
            msg = f"{quoted} beats carry narrative captions but at most {cap} allowed at {narrative_share}%; re-write the excess beats without quoted captions"
            raise ValueError(msg)
    return data


def format_arc(episode_id: str, episodes: list[dict[str, Any]]) -> dict[str, Any]:
    """Position *episode_id* within the season's episode list.

    Returns {"index": 1-based position, "total": episode count, "id": id};
    the index defaults to the middle of the season when the id is unknown.
    """
    ids = [str(e.get("id", "")) for e in episodes]
    total = len(ids) or 1
    index = ids.index(episode_id) + 1 if episode_id in ids else max(1, total // 2)
    return {"index": index, "total": total, "id": episode_id}


def format_prior_arc(prior: list[dict[str, Any]], max_entries: int = 4) -> list[str]:
    """Condense prior episode results into arc-history lines for the prompts.

    Keeps the LAST *max_entries* episodes (the story just before the current
    one is what matters) plus the opening episode for context.
    """
    lines: list[str] = []
    window = prior if len(prior) <= max_entries else [*prior[:1], *prior[-max_entries:]]
    for item in window:
        beats = "; ".join(str(b) for b in item.get("beats", [])[:3])
        lines.append(f"{item['id']} (end state): {item['summary']} Beats: {beats}")
    return lines


def generate_season_summary(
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
            log.info("Prompts: reuse file='%s'", out.name)
            return cached
    parts = [
        *hints_directive(cfg),
        *story_directive(cfg),
    ]
    if not is_story(cfg):
        parts.append(f"Song analysis: {json.dumps(insights)}")
    parts.append(f"Character bible: {json.dumps(character)}")
    if style:
        parts.append(f"Visual style: {json.dumps(style)}")
    parts.append("Write the season synopsis, the consistent visual direction, and the recurring motifs. JSON only.")
    extra = prompt_text_field(cfg, "prompt_instructions")
    if extra:
        parts.append(extra)
    data = llm_tools.chat_json(
        llm,
        _system_prompt(SEASON_SUMMARY_SYSTEM, cfg),
        "\n".join(parts),
        validate=validate_season_summary,
    )
    config.save_json(out, data)
    log.info(
        "Prompts: season summary='%s'",
        str(data.get("synopsis", ""))[:120],
    )
    return data


def generate_episode_summary(
    cfg: Any,
    llm: Any,
    season_summary: dict[str, Any],
    insights: dict[str, Any],
    character: dict[str, Any],
    episode: dict[str, Any],
    hints: list[tuple[float, float, str]],
    prompt_dir: Path,
    force: bool,
    position: dict[str, Any] | None = None,
    prior_lines: list[str] | None = None,
    tweaks: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Per-episode guideline within the season arc: cached JSON, LLM when needed.

    *tweaks* (text_share/cuts/character_pct sampled by the guides workflow)
    are baked into the saved JSON so the prompts workflow reads them
    verbatim, and are stated in the LLM call so the beats fit the plan.
    """
    out = prompt_dir / f"{cfg.season}-{episode['id']}-summary.json"
    if out.is_file() and not force:
        cached = _load_optional_json(out)
        if cached:
            log.info("Prompts: reuse file='%s'", out.name)
            return cached
    duration = float(episode["end"]) - float(episode["start"])
    parts = [
        *hints_directive(cfg),
        *story_directive(cfg),
        f"Season bible: {json.dumps(season_summary)}",
    ]
    if not is_story(cfg):
        parts.append(f"Song analysis: {json.dumps(insights)}")
    if is_story(cfg):
        parts.append(f"Story episode {episode['id']} of the season; the clip runs {duration:.2f} seconds on its own 0-based timeline - time every beat on that timeline.")
    else:
        parts.append(
            f"Episode {episode['id']} covers [{episode['start']}, {episode['end']}]"
            " seconds of the song; the clip's own timeline runs 0 to"
            f" {duration:.2f} seconds - time every beat on that 0-based timeline."
        )
    parts.append(f"Character bible: {json.dumps(character)}")
    if position is not None:
        parts.append(f"This is episode {position['index']} of {position['total']}. The previous episodes left the story in this state:")
        parts.extend(f" - {line}" for line in (prior_lines or []))
    if hints:
        # shift the aligned lyric cues onto the clip timeline: the whole
        # call speaks one 0-based clock so the beats come out clip-relative
        offset = float(episode["start"])
        cue_lines = [f"  ({item[0] - offset:.1f}s) {item[2]}" for item in hints]
        parts.append("Aligned lyrics on the clip timeline (seconds from clip start):\n" + "\n".join(cue_lines))
    narrative_share: int | None = None
    if tweaks is not None:
        # the narrative-caption budget exists in both modes; the lyrics
        # text-share budget only where lyric cues do (story seasons have
        # none, and stating one floods the guideline with typed text)
        narrative = f"a narrative-caption budget of {tweaks['narrative_share']}% of the beats" if "narrative_share" in tweaks else None
        if is_story(cfg):
            planned = f"{narrative}, about {tweaks['cuts']} camera cuts, and the character in about {tweaks['character_pct']}% of the sequences"
        else:
            planned = (
                f"a lyrics on-screen-text budget of {tweaks['text_share']}%"
                + (f", {narrative}" if narrative else "")
                + f", about {tweaks['cuts']} camera cuts, and the character in about {tweaks['character_pct']}% of the sequences"
            )
        parts.append(f"Planned parameters baked into this episode's plan: {planned} - write the beats so these settings make sense.")
        narrative_share = tweaks.get("narrative_share")
    order = "episode order" if is_story(cfg) else "song order"
    parts.append(f"Summarize what this episode shows within the season arc, with the key visual beats in {order}. JSON only.")
    extra = prompt_text_field(cfg, "prompt_instructions")
    if extra:
        parts.append(extra)
    data = llm_tools.chat_json(
        llm,
        _system_prompt(EPISODE_SUMMARY_SYSTEM, cfg),
        "\n".join(parts),
        validate=lambda raw: validate_episode_summary(raw, narrative_share),
        # keep the request in the audit trail so the UI can show what
        # generated the per-episode guidelines
        capture=prompt_dir,
    )
    if tweaks is not None:
        data["tweaks"] = dict(tweaks)
    config.save_json(out, data)
    log.info(
        "Prompts: episode id='%s' summary='%s'",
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
        msg = f"prompt sha256 mismatch: header says {recorded[:12]}..., body hashes to {actual[:12]}..."
        raise ValueError(msg)
    return header


def prompt_is_stale(path: Path, episode: dict[str, Any]) -> bool:
    """True when an existing prompt file no longer describes *episode*.

    A song swap (re-analyze) moves every cut while the old prompt files stay
    behind; their recorded source/span then disagree with the episode entry,
    and the run must regenerate instead of silently reusing them.
    """
    try:
        header, _ = split_prompt(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if header.get("episode", "") != str(episode.get("id", "")):
        return True
    source = str(episode.get("file", ""))
    if source and header.get("source", "") != source:
        return True
    start, end = episode.get("start"), episode.get("end")
    return isinstance(start, (int, float)) and not isinstance(start, bool) and isinstance(end, (int, float)) and header.get("span", "") != f"{timecode(float(start))}-{timecode(float(end))}"


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        log.warning("Prompts: file='%s' invalid JSON error='%s'; treating as absent", path.name, exc)
        return None


def merge_word_timestamps(entries: list[Any], max_gap: float = 1.5, max_words: int = 10) -> list[tuple[float, float, str]]:
    """Collapse word-level timestamps into phrase-level lines.

    qwen3-asr produces word-level timestamps, and its aligned output can carry
    zero-duration entries (every word sharing one timestamp), so gap-based
    grouping is unreliable: one-word lyric cues are noise either way. Always
    join consecutive words - a phrase ends after `max_words` words or a
    punctuation-ending word, and entries further than `max_gap` seconds apart
    from the phrase's last word also break it.
    """
    words: list[_WordTiming] = []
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
    group: list[_WordTiming] = []
    for word in words:
        text = word[2].strip()
        ended = bool(group) and bool(text) and (len(group) >= max_words or text[-1] in ".!?…" or word[0] - group[-1][1] > max_gap)
        if group and ended:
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


# trailing words that make a cue a dangling fragment when the phrase ends on
# them ("... hype that's", "... sing with me"): grammatical glue, not words a
# sign or graffiti would carry. At most CUE_MAX_TRIMS are removed per cue so
# repeated hooks ("oh my", "la la") are never eaten alive.
_DANGLING_TAIL = re.compile(
    r"(?:^|\s)+(and|but|or|so|then|that|this|those|these|of|in|on|at|to|for|with|from"
    r"|the|a|an|is|are|was|were|do|does|did|i'm|we're|they're|you're|he's|she's"
    r"|it's|that's|what's|let's|there's|don't|doesn't|didn't|can't|won't|i|we|you"
    r"|my|your|his|her|our|me|him|us|them)$",
    re.IGNORECASE,
)
CUE_MAX_TRIMS = 2
# characters stripped from both cue ends: whitespace, ASCII quotes/backtick,
# curly quotes, sentence punctuation, ellipsis, trailing hyphen
_CUE_TRIM_CHARS = " \t\"'`“”‘’.,;:!?…-"  # noqa: RUF001  # ambiguous unicode quotes


def clean_cue_text(text: str) -> str:
    """Deterministically de-fragment one raw ASR lyric cue.

    Collapses whitespace, strips surrounding quotes/punctuation, and trims at
    most `CUE_MAX_TRIMS` trailing dangling-fragment words. Mid-phrase words
    are never touched; an empty result means nothing renderable is left.
    """
    cleaned = " ".join(text.split()).strip(_CUE_TRIM_CHARS)
    for _ in range(CUE_MAX_TRIMS):
        trimmed = _DANGLING_TAIL.sub("", cleaned).strip(_CUE_TRIM_CHARS)
        if trimmed == cleaned:
            break
        cleaned = trimmed
        if not cleaned:
            break
    return cleaned


def dedupe_cues(cues: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """Drop repeated cue texts at (near-)identical times.

    qwen3-asr alternative hypotheses repeat the same phrase at the same word
    timestamp; only exact-normalized duplicates within 0.1s collapse, so a
    repeated hook at genuinely different times survives.
    """
    keep: list[tuple[float, float, str]] = []
    seen: set[tuple[float, str]] = set()
    for cue in cues:
        normalized = re.sub(r"[^a-z0-9' ]", "", cue[2].lower()).strip()
        key = (round(cue[0], 1), normalized)
        if key in seen:
            continue
        seen.add(key)
        keep.append(cue)
    return keep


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
    ref_vocals: bool = False,
    position: dict[str, Any] | None = None,
    prior_lines: list[str] | None = None,
    text_share: int = DEFAULT_TEXT_SHARE_PCT,
    narrative_share: int = DEFAULT_NARRATIVE_SHARE_PCT,
    cuts: int = 4,
    character_pct: int = 65,
) -> str:
    duration = float(episode["end"]) - float(episode["start"])
    parts = [
        *hints_directive(cfg),
        *story_directive(cfg),
        DIRECTOR_DIRECTIVES,
        f"Season bible: {json.dumps(season_summary)}",
    ]
    if is_story(cfg):
        parts.append(f"Story episode {episode['id']}: the clip is standalone and its own timeline runs 0 to {duration:.2f} seconds.")
    else:
        parts.append(f"Song: {cfg.song}. Insights: {json.dumps(insights)}")
        parts.append(f"Episode {episode['id']} is song seconds [{episode['start']}, {episode['end']}] but the video clip is standalone: its own timeline runs 0 to {duration:.2f} seconds.")
    parts.append(f"Episode summary: {json.dumps(episode_summary)} (its beat timings are already on this clip's 0-based timeline: keep them, do not re-map them to song time)")
    parts.append(f"Series bible: {json.dumps(character)}")
    parts.append("Reference the character in sequence prompts ONLY via the literal token @character.")
    parts.append(f"Feature @character in about {character_pct}% of the sequences; the remainder stay scenery, objects, light, the world itself.")
    if position is not None:
        parts.append(f"This is episode {position['index']} of {position['total']}. The story just before this clip left off here:")
        parts.extend(f" - {line}" for line in (prior_lines or []))
        parts.append(
            "Continue from that state: advance the story and change something"
            " concrete (stake, location, relationship to the camera, palette)"
            " versus the previous episodes. Do NOT restate the whole arc or"
            " re-establish the world - the season bible and prior-episode"
            " lines already did; start the clip in the new state."
        )
    if ref_audio:
        parts.append(
            "This clip is generated with the song segment attached as a"
            " reference audio named @sound (the original song audio for"
            " this exact span). When it helps - choreography,"
            " beat/drop sync, scene energy - reference the sound in the"
            " sequence prompts ONLY via the literal token @sound; never"
            " narrate it as a separate uploaded track or a source of"
            " dialogue text."
        )
    if ref_vocals:
        parts.append(
            "The clean vocals-only audio for this exact span is attached"
            " as a reference audio named @vocals. Use it for lip-sync: when"
            " the character sings, their mouth follows the vocal line in"
            " this reference, not the full mix. Reference it ONLY via the"
            " literal token @vocals; never narrate it as a separate track."
        )
    if style:
        parts.append(f"Visual style to keep consistent: {json.dumps(style)}")
    if hints:
        cue_lines = [f"  {index}. ({timecode(item[0])}) {item[2]}" for index, item in enumerate(hints, 1)]
        parts.append(
            "Lyrics overlapping this episode, numbered, with clip-relative"
            " timecodes (0 = clip start).\n"
            "YOU decide what happens to each line - in the 'lyrics' field of"
            " your JSON give one entry per cue, in this exact order, choosing"
            " exactly one use:\n"
            ' - "lip-sync": @character mouths those exact words at that time'
            " (for sung lines; they get executed against @vocals);\n"
            ' - "on-screen text": the phrase appears as diegetic text in the'
            " frame near that time (sign, graffiti, text on an object);\n"
            ' - "imagery": the phrase guides scene design and story beats'
            " only - fold it into the sequence prompts;\n"
            ' - "skip": the cue is ignored entirely.\n'
            "Mix the uses - lip-syncing every line is wrong; instrumentals or"
            " repeated hooks can be imagery or skipped." + budget_line(len(hints), text_share) + " Cues:\n" + "\n".join(cue_lines)
        )
    # the narrative channel (story-caption text inside the sequence prompts)
    # is budgeted independently of the lyrics on-screen-text channel above
    parts.append(narrative_budget_line(max(cuts + 1, 1), narrative_share))
    energy = "sound" if is_story(cfg) else "music-energy"
    parts.append(
        f"Write about {max(cuts + 1, 1)} sequences - about {cuts} camera"
        " cuts between your shots - with clip-relative"
        f" second timecodes inside [0, {duration:.2f}]"
        " (0 = the clip's first frame). Each prompt: camera, action,"
        f" lighting, {energy} sync. Unique engaging visual narrative;"
        " character need not appear in every sequence. JSON only."
    )
    extra = prompt_text_field(cfg, "prompt_instructions")
    if extra:
        parts.append(extra)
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
    ref_vocals: bool = False,
    position: dict[str, Any] | None = None,
    prior_lines: list[str] | None = None,
    text_share: int = DEFAULT_TEXT_SHARE_PCT,
    narrative_share: int = DEFAULT_NARRATIVE_SHARE_PCT,
    cuts: int = 4,
    character_pct: int = 65,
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
        ref_vocals=ref_vocals,
        position=position,
        prior_lines=prior_lines,
        text_share=text_share,
        narrative_share=narrative_share,
        cuts=cuts,
        character_pct=character_pct,
    )
    sequences, lyric_uses = llm_tools.chat_json(
        llm,
        _system_prompt(PROMPT_SYSTEM, cfg),
        prompt,
        # each clip has its own timeline: validate [0, duration]; the
        # director assigns every lyric cue a use we then render verbatim,
        # and the narrative-caption budget caps the quoted-text channel
        validate=lambda data: validate_prompt_plan(
            data,
            0.0,
            end - start,
            len(hints),
            text_share,
            narrative_cap=round(max(cuts + 1, 1) * narrative_share / 100),
        ),
        capture=capture,
    )
    # warn-only audit of the plan that just passed structural validation:
    # coverage slips and out-of-clip cue decisions go to the run log
    for problem in validate_prompt_output(end - start, sequences, hints, lyric_uses):
        log.warning("Prompts: post-check episode='%s' problem='%s'", episode["id"], problem)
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
        lyric_uses=lyric_uses,
    )


def resolve_tweak_ranges(
    text_range: tuple[int, int] | None,
    narrative_range: tuple[int, int] | None,
    cuts_range: tuple[int, int] | None,
    character_range: tuple[int, int] | None,
    cfg: Any,
) -> tuple[tuple[int, int], tuple[int, int], tuple[int, int], tuple[int, int]]:
    """Resolve per-episode tweak ranges: run overrides win, else season config.

    Returns ((text_share_min, text_share_max), (narrative_share_min,
    narrative_share_max), (cuts_min, cuts_max), (character_min,
    character_max)); raises ConfigError on out-of-bounds values or min > max.
    """
    text = text_range if text_range is not None else (cfg.text_share_min, cfg.text_share_max)
    narrative = narrative_range if narrative_range is not None else (cfg.narrative_share_min, cfg.narrative_share_max)
    cuts = cuts_range if cuts_range is not None else (cfg.cuts_min, cfg.cuts_max)
    character = character_range if character_range is not None else (cfg.character_min, cfg.character_max)
    if not 0 <= text[0] <= text[1] <= 100:
        msg = f"text share range must be 0-100 with min <= max (got {text})"
        raise ConfigError(msg)
    if not 0 <= narrative[0] <= narrative[1] <= 100:
        msg = f"narrative share range must be 0-100 with min <= max (got {narrative})"
        raise ConfigError(msg)
    if not 0 <= cuts[0] <= cuts[1] <= 10:
        msg = f"cuts range must be 0-10 with min <= max (got {cuts})"
        raise ConfigError(msg)
    if not 0 <= character[0] <= character[1] <= 100:
        msg = f"character range must be 0-100 with min <= max (got {character})"
        raise ConfigError(msg)
    return text, narrative, cuts, character


@dataclass
class SeasonContext:
    """Inputs shared by the guides and prompts workflows (loaded once)."""

    cfg: Any
    project: Any
    dirs: dict[str, Path]
    episodes: list[Any]
    insights: dict[str, Any]
    character: dict[str, Any]
    style: dict[str, Any] | None
    aligned: dict[str, Any] | None
    vocals_path: Path | None


def load_season_context(root: Path, account: str, season: str, use_lyrics: bool = True) -> SeasonContext:
    """Load the analysis/bibles/lyrics inputs both prompt-stage workflows share."""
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
    # merge deterministic beat/drop telemetry from the `socials madmom`
    # artifact when it exists AND its recorded song sha matches the current
    # song; otherwise the LLM-only insights stand
    madmom_song = dirs["audio"] / cfg.song_file if cfg.song_file else None
    madmom_data = _madmom_load(dirs["analysis"] / MADMOM_PATH, madmom_song) if madmom_song else None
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
            "Prompts: madmom bpm=%s drop=%s merged into prompt insights",
            madmom_data.get("bpm"),
            madmom_data.get("drop_time_sec"),
        )
    character = _load_optional_json(dirs["image_analysis"] / "character.json")
    if character is None:
        msg = f"no character.json in {dirs['image_analysis']}; run socials image first"
        raise ConfigError(msg)
    style = _load_optional_json(dirs["image_analysis"] / "style.json")
    song_stem = Path(cfg.song_file).stem if cfg.song_file else "song"

    # the lip-sync reference (@vocals) only makes sense when the asr step
    # produced a vocals stem for this season
    def _vocals_candidate(suf: str) -> Path:
        return dirs["asr"] / f"{song_stem}-vocals{suf}"

    vocals_path: Path | None = next(
        (p for p in map(_vocals_candidate, (".mp3", ".wav")) if p.is_file()),
        None,
    )
    # prefer word-aligned lyrics; with use_lyrics disabled the extracted file
    # is simply ignored
    lyrics_path = dirs["asr"] / f"{song_stem}-lyrics-aligned.json"
    aligned = _load_optional_json(lyrics_path)
    if aligned is not None and use_lyrics:
        # qwen3-asr word timings can carry zero-duration entries (every word
        # sharing one timestamp): always re-merge into phrases so cues are
        # never single words; the merge keeps any existing phrase structure
        raw = aligned.get("timestamps") or []
        phrases = merge_word_timestamps(raw)
        # de-fragment the raw ASR text deterministically (trailing dangling
        # words, repeated same-time hypotheses) before any LLM ever sees a
        # cue, so decided on-screen text is built on clean input
        cleaned = [(s, e, text) for s, e, text in ((p[0], p[1], clean_cue_text(p[2])) for p in phrases) if text]
        cues = dedupe_cues(cleaned)
        aligned = {"timestamps": [tuple(c) for c in cues]}
        log.info(
            "Prompts: lyrics file='%s' cues=%d after merging %d -> %d after cleanup",
            lyrics_path.name,
            len(phrases),
            len(phrases),
            len(cues),
        )
    elif aligned is not None:
        log.info("Prompts: lyrics present but use-lyrics is off; ignoring for this run")
        aligned = None
    project = config.load_project_config(root)
    return SeasonContext(
        cfg=cfg,
        project=project,
        dirs=dirs,
        episodes=episodes,
        insights=insights,
        character=character,
        style=style,
        aligned=aligned,
        vocals_path=vocals_path,
    )


def baked_tweaks(
    guide: dict[str, Any],
    episode_id: str,
    ranges: tuple[tuple[int, int], tuple[int, int], tuple[int, int], tuple[int, int]],
) -> dict[str, int]:
    """Per-episode tweak values from a guideline JSON; roll + warn when absent.

    Returns one value per knob ({"text_share", "narrative_share", "cuts",
    "character_pct"}). Guides written before the guides/prompts split (or
    before the narrative knob) carry no or partial "tweaks": the missing
    values are sampled within the season ranges at prompts time instead of
    failing, with a log line explaining the gap. Story guidelines carry no
    text_share (story seasons have no lyric cues); its default never reaches
    a prompt there.
    """
    text, narrative, cuts, character = ranges
    raw = guide.get("tweaks")
    values = {
        "text_share": random.randint(*text),
        "narrative_share": random.randint(*narrative),
        "cuts": random.randint(*cuts),
        "character_pct": random.randint(*character),
    }
    if isinstance(raw, dict):
        try:
            for key in ("text_share", "narrative_share", "cuts", "character_pct"):
                if key in raw:
                    values[key] = int(raw[key])
            return values
        except (TypeError, ValueError):
            log.warning("Prompts: episode='%s' guideline tweaks malformed; resampling within ranges", episode_id)
            return {"text_share": random.randint(*text), "narrative_share": random.randint(*narrative), "cuts": random.randint(*cuts), "character_pct": random.randint(*character)}
    log.warning(
        "Prompts: episode='%s' guideline carries no tweaks; sampled %s",
        episode_id,
        " ".join(f"{key}={value}" for key, value in values.items()),
    )
    return values


def prompts(
    root: Path,
    account: str,
    season: str,
    force: bool,
    dry_run: bool,
    ref_audio: bool | None = None,
    use_lyrics: bool = True,
    ref_vocals: bool = True,
    episodes: str = "",
) -> int:
    """Final prompt stage: one LLM director call per episode, consuming guides.

    The guides-workflow artifacts must exist (run `socials guides` first):
    the season bible plus one guideline per episode. Every guideline's baked
    "tweaks" values drive the lyrics-text/narrative-caption/cuts/
    character-presence directives.
    """
    ctx = load_season_context(root, account, season, use_lyrics=use_lyrics)
    cfg = ctx.cfg
    # CLI flag wins over the season config; with neither, ref audio stays off
    ref_audio_on: bool = cfg.ref_audio if ref_audio is None else ref_audio
    if is_story(cfg):
        # a story season has no song segment to attach: leaving ref audio on
        # would leave a dangling "@sound" reference in every episode prompt
        # while the video step silently submits without any audio reference
        ref_audio_on = False
    ref_vocals_on = ref_vocals and ctx.vocals_path is not None
    if ref_vocals and ctx.vocals_path is None:
        log.info("Prompts: ref-vocals requested but no vocals stem exists; run asr first")
    prompt_dir = ctx.dirs["prompt"]
    season_path = prompt_dir / f"{cfg.season}-summary.json"
    season_summary = _load_optional_json(season_path)
    if season_summary is None:
        msg = f"{season_path}: no season guide yet; run socials guides first"
        raise ConfigError(msg)
    # every episode guideline must exist before the first LLM call: a partial
    # guide set would silently tear holes in the story arc
    guides_by_id: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for episode in ctx.episodes:
        episode_id = config.validate_episode(str(episode.get("id", "")))
        guide = _load_optional_json(prompt_dir / f"{cfg.season}-{episode_id}-summary.json")
        if guide is None:
            missing.append(episode_id)
        else:
            guides_by_id[episode_id] = guide
    if missing:
        msg = f"no episode guides for {', '.join(missing)}; run socials guides first"
        raise ConfigError(msg)
    # only reached for guides written before the guides/prompts split
    tweak_ranges = resolve_tweak_ranges(None, None, None, None, cfg)
    # an episode filter scopes the LLM calls; episodes outside the filter are
    # skipped but still feed the next episode's prior-arc context
    selected: list[str] | None = parse_episodes_filter(episodes) if episodes else None

    # one LLM action per episode: the director call; skips/failures still
    # advance the bar so the run always reaches its total
    steps = len(ctx.episodes)
    done = 0
    progress.begin(steps, "prompts")
    failures = 0
    did_work = False  # any prompt generated; an all-skipped pass exits EXIT_REUSED
    # sequential episode loop: the story must evolve, so each episode is
    # told where the previous ones left off (condensed) and what number it
    # is in the season; prior guides stay in-memory only
    prior: list[dict[str, Any]] = []
    for episode in ctx.episodes:
        # a cancelled run stops here; the in-flight call unwinds and the
        # remaining episodes never get submitted
        progress.raise_if_cancelled()
        try:
            episode_id = config.validate_episode(str(episode.get("id", "")))
            guide = guides_by_id[episode_id]
            # the guideline exists regardless of the prompt file, so it feeds
            # the next episode's prior-episode context even when this prompt
            # fails (the arc never loses an entry)
            prior.append(
                {
                    "id": episode_id,
                    "summary": guide.get("summary", ""),
                    "beats": guide.get("beats", []),
                }
            )
            if selected is not None and episode_id not in selected:
                log.info("Prompts: skipping outside episodes filter episode='%s'", episode_id)
                done += 1
                progress.report(done, steps, f"{episode_id} skipped")
                continue
            out = prompt_dir / f"{cfg.season}-{episode_id}.txt"
            if out.is_file() and not force and not dry_run:
                if prompt_is_stale(out, episode):
                    # the file exists but describes an older cut of the song:
                    # regenerate so the prompts never stay coherently stale
                    log.info("Prompts: regenerating stale prompt file='%s' episode moved", out.name)
                else:
                    log.info("Prompts: skipping existing file='%s'", out.name)
                    done += 1
                    progress.report(done, steps, f"{episode_id} skipped")
                    continue
            position = format_arc(episode_id, ctx.episodes)
            prior_lines = format_prior_arc(prior[:-1]) or None
            tweaks = baked_tweaks(guide, episode_id, tweak_ranges)
            # DEBUG only: the guides workflow already stamped these values at
            # INFO when it rolled and baked them; a standalone prompts run on
            # cached guides still leaves a trace here without doubling the log
            log.debug(
                "Prompts: episode='%s' tweaks=%s",
                episode_id,
                " ".join(f"{key}={value}" for key, value in tweaks.items()),
            )
            text = _prompt_for_episode(
                cfg,
                ctx.project.llm,
                ctx.insights,
                ctx.character,
                ctx.style,
                ctx.aligned,
                episode,
                season_summary,
                guide,
                capture=prompt_dir,
                ref_audio=ref_audio_on,
                ref_vocals=ref_vocals_on,
                position=position,
                prior_lines=prior_lines,
                text_share=tweaks["text_share"],
                narrative_share=tweaks["narrative_share"],
                cuts=tweaks["cuts"],
                character_pct=tweaks["character_pct"],
            )
            did_work = True
            if dry_run:
                log.info("Prompts: === '%s' ===\n%s", out.name, text)
                done += 1
                progress.report(done, steps, f"{episode_id} prompt")
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            log.info("Prompts: prompt saved file='%s'", out)
            done += 1
            progress.report(done, steps, f"{episode_id} prompt")
        except (llm_tools.LlmError, ConfigError, KeyError, ValueError, OSError) as exc:
            # OSError too: an unwritable prompt dir fails this episode only,
            # never the whole season loop (the caption workflow does the same)
            failures += 1
            label = episode.get("id", "?") if isinstance(episode, dict) else "?"
            log.error("Prompts: episode='%s' failed error='%s'", label, exc)
            done += 1
            progress.report(done, steps, f"{label} failed")
            continue
    if failures:
        msg = f"Prompts: failed episodes={failures}"
        log.error(msg)
        return 1
    log.info("Prompts: complete episodes=%d", len(ctx.episodes))
    return config.EXIT_REUSED if not did_work else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials prompts", description="Generate episode prompts")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--force", action="store_true", help="regenerate existing prompt files")
    parser.add_argument("--episodes", default="", help="comma-separated episode filter (e01,e03)")
    parser.add_argument(
        "--ref-audio",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=("write prompts that reference the attached song segment as @sound (default: season config)"),
    )
    parser.add_argument(
        "--use-lyrics",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=("feed extracted lyrics into the prompts as cues; --no-use-lyrics ignores them entirely (no effect when no lyrics exist)"),
    )
    parser.add_argument(
        "--ref-vocals",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=("write prompts that reference the vocals stem as @vocals for lip-sync (no effect when no vocals stem exists)"),
    )
    parser.add_argument("--dry-run", action="store_true", help="log rendered prompts to stdout, write nothing")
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
            use_lyrics=bool(args.use_lyrics),
            ref_vocals=bool(args.ref_vocals),
            episodes=str(args.episodes),
        )
    except (ConfigError, llm_tools.LlmError) as exc:
        log.error("Prompts: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
