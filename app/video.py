"""Workflow 7 - generate the episode video renders (docs/PLAN-4.md phase B).

Per episode: one provider reference-to-video call (pixverse v7 by default;
vidlab reference models supported - docs/PLAN-11.md), character image as
subject reference; base64 data URI first, upload fallback once on provider
error); the raw render lands in video/raw/. All local post-processing lives in
the finalize workflow (app/finalize.py): 7b reattach the original song segment
audio, 7c compress, 7d concatenate the full season. Progress lives in
video/manifest.json: completed entries are skipped while their
prompt_sha256 matches; failed/stale entries retry. --preview generates only
e01 at 480p. Run: `python -m app.video` or `socials video`.

Season configs with `video_backend: "local"` (docs/PLAN-10.md) bypass the
client submodule entirely: each episode runs a `tela render` command assembled
by app/tela.py on this machine, one episode at a time (single GPU), with the
same manifest bookkeeping.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from app import config, progress, tela
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app.analyze_image import find_char_images
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log, set_project

PREVIEW_EPISODE = "e01"
PREVIEW_QUALITY = "480p"
# PixVerse v7 accepts 1-60 s per the platform capability map
# (docs.platform.pixverse.ai/model-capability-map); the 3 s floor is our own
# minimum, the 60 s ceiling matches the provider.
DURATION_MIN = 3
DURATION_MAX = 60
# PixVerse V7 reference audio: each audio reference clip is at most 30 s AND
# all audio references together must not exceed 30 s (docs
# platform.pixverse.ai/reference-to-video-fusion; live-verified: two ~19 s
# clips were rejected with 400017 "invalid param"). The clips are the episode's
# full song segment (@sound) and full vocals span (@vocals), so the provider's
# budget is the limit on episode length when both are sent: an episode over
# AUDIO_TOTAL_MAX_SECONDS / 2 logs a warning and is still attempted - the
# provider's verdict is final (shorten the episodes or run the video step
# without --ref-vocals / --ref-audio if it rejects).
AUDIO_TOTAL_MAX_SECONDS = 30.0
# Prompts cite references with the literal tokens @character/@sound/@vocals.
# VidLab reference models instead cite attached media positionally, so the
# submitted body rewrites the tokens: @Image 1 is the character image,
# @Audio 1 the song segment, @Audio 2 the vocals clip (the order
# build_audio_references returns). The prompt FILE keeps its provider-agnostic
# tokens and sha; only the wire body differs.
VIDLAB_TOKEN_REPLACEMENTS = (
    ("@character", "@Image 1"),
    ("@sound", "@Audio 1"),
    ("@vocals", "@Audio 2"),
)
# Kie reference models each cite attached media differently (cli/kie.py names
# the entries: pixverse v7 / muse Audio1+Image1, kling-4.0 image_1+Voice1,
# happywan bare Image1/Audio1, magi-2 expects prose). The audio slots follow
# build_audio_references order (song segment first, vocals second) and are
# numbered positionally over the references actually sent, so a vocals-only
# run cites its first slot. Unknown models keep the prompt untouched.
KIE_TOKEN_STYLES: dict[str, tuple[str, str | None]] = {
    "magi-2/reference-to-video": ("the first reference image", None),
    "muse/video-2-0": ("@Image1", "@Audio{}"),
    "pixverse-v7/reference-to-video": ("@Image1", "@Audio{}"),
    "kling-4.0/reference-to-video": ("@image_1", "@Voice{}"),
    "happywan/video": ("Image1", "Audio{}"),
    "happywan/video-prime": ("Image1", "Audio{}"),
}
MANIFEST_NAME = "manifest.json"
RAW_DIR = "raw"
REF_STRATEGY = "data-uri"  # set once any episode succeeds with it (logged)
MAX_WORKERS = 5  # concurrent provider renders (one thread per worker)
SUBMIT_MAX_ATTEMPTS = 8
SUBMIT_RETRY_MIN_DELAY = 10.0
SUBMIT_RETRY_MAX_DELAY = 120.0


@dataclass
class EpisodeEntry:
    """One episode line of video/manifest.json (PLAN-4 step 10)."""

    id: str
    provider: str = ""
    model: str = ""
    status: str = "pending"  # pending | completed | failed
    prompt_file: str = ""
    prompt_sha256: str = ""
    music_segment: str = ""
    request_id: str | None = None
    credits: float | None = None
    url: str | None = None
    file: str = ""
    started_at: str = ""
    finished_at: str = ""
    error: str = ""
    compress: str = "pending"  # pending | done | manual | failed | skipped
    compress_error: str = ""
    preview: bool = False
    wire_request: str = ""  # JSON file with the provider request (base64 stubbed)
    wire_response: str = ""  # JSON file with the provider response (base64 stubbed)


@dataclass
class Manifest:
    """video/manifest.json; entries keyed by episode id."""

    version: int = config.CONFIG_VERSION
    entries: dict[str, EpisodeEntry] = field(default_factory=dict)

    def entry(self, episode: str) -> EpisodeEntry:
        if episode not in self.entries:
            self.entries[episode] = EpisodeEntry(id=episode)
        return self.entries[episode]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "entries": {key: asdict(value) for key, value in self.entries.items()},
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> Manifest:
        version = data.get("version", config.CONFIG_VERSION)
        if version != config.CONFIG_VERSION:
            msg = f"manifest version {version!r} unsupported (expected {config.CONFIG_VERSION})"
            raise ConfigError(msg)
        manifest = Manifest(version=version)
        for key, value in (data.get("entries") or {}).items():
            known = {f.name for f in fields(EpisodeEntry)}
            manifest.entries[key] = EpisodeEntry(**{k: v for k, v in value.items() if k in known})
        return manifest


def manifest_path(dirs: dict[str, Path]) -> Path:
    return dirs["video"] / MANIFEST_NAME


def load_manifest(dirs: dict[str, Path]) -> Manifest:
    path = manifest_path(dirs)
    if not path.is_file():
        return Manifest()
    return Manifest.from_dict(config.load_json(path))


_MANIFEST_LOCK = threading.Lock()


def save_manifest(dirs: dict[str, Path], manifest: Manifest) -> None:
    # lock around both the snapshot and the write: worker threads mutate the
    # shared manifest, so concurrent saves must not interleave.
    with _MANIFEST_LOCK:
        data = manifest.to_dict()
    config.save_json(manifest_path(dirs), data)


def clamp_duration(episode_duration: float) -> int:
    """Episode video length: one clamped model call (PLAN-4 step 8)."""
    requested = round(episode_duration)
    clamped = min(DURATION_MAX, max(DURATION_MIN, requested))
    if clamped != requested:
        # silent truncation used to strand the tail of long episodes without a
        # trace: surface the cap whenever it actually bites
        log.info(
            "Video: episode duration clamped requested=%ds clamped=%ds supported=%d..%ds",
            requested,
            clamped,
            DURATION_MIN,
            DURATION_MAX,
        )
    return clamped


def episode_video_duration(source: list[dict[str, Any]], cfg: Any) -> int:
    """Clamped duration for one episode from its episodes.json span.

    Falls back to the configured target when the entry carries no numeric
    start/end (a hand-edited or partial episodes file): indexing the raw keys
    directly would raise KeyError and fail the whole run.
    """
    if source and all(isinstance(source[0].get(key), (int, float)) for key in ("start", "end")):
        return clamp_duration(float(source[0]["end"]) - float(source[0]["start"]))
    return clamp_duration(cfg.episode_duration)


def parse_episodes_filter(text: str) -> list[str]:
    """'e01,e03' -> ['e01', 'e03']; empty/blank yields []."""
    ids = [config.validate_episode(part.strip()) for part in text.split(",") if part.strip()]
    if len(set(ids)) != len(ids):
        msg = f"duplicate episode ids in filter: {text}"
        raise ConfigError(msg)
    return ids


def video_name(cfg: Any, episode: str) -> str:
    # account + song are already implied: files live in <project>/<account>/<season>/
    return f"{cfg.season}-{episode}.mp4"


def full_name(cfg: Any) -> str:
    """Name of the whole-season concatenated video."""
    return f"{cfg.season}-full.mp4"


def _latest_mtime(paths: list[Path]) -> float:
    return max((p.stat().st_mtime for p in paths), default=0.0)


def prompt_sha256(prompt_file: Path) -> str:
    """sha256 of the full prompt file bytes (stale detection key)."""
    return hashlib.sha256(prompt_file.read_bytes()).hexdigest()


def entry_is_current(entry: EpisodeEntry, sha: str, dirs: dict[str, Path]) -> bool:
    """Skip an entry only when completed, a render exists, and prompt unchanged.

    The render may sit in raw/ (generated, not yet finalized) or already have
    been delivered into video/; either way the provider spend is done.
    """
    if entry.status != "completed" or entry.prompt_sha256 != sha or not entry.file:
        return False
    raw_dir = dirs.get(RAW_DIR)
    if raw_dir is not None and (raw_dir / entry.file).is_file():
        return True
    return (dirs["video"] / entry.file).is_file()


def needs_generation(entry: EpisodeEntry, sha: str) -> bool:
    """True when the entry must (re)generate: new, failed, or prompt changed."""
    return entry.status != "completed" or entry.prompt_sha256 != sha


# 7c target codec, set from the project codecs settings by video()
_TARGET_CODEC = config.DEFAULT_CODEC_NAME


def set_codec(codec: str) -> None:
    """Point the 7c finished-file check at this codec family."""
    global _TARGET_CODEC
    _TARGET_CODEC = codec


def is_final(path: Path) -> bool:
    """True when the file already carries the configured 7c codec."""
    try:
        return ffmpeg_tools.probe_video_codec(path) == ffmpeg_tools.final_codec_name(_TARGET_CODEC)
    except ffmpeg_tools.FfmpegError:
        return False


def build_references(char_image: Path, strategy: str) -> list[dict[str, Any]]:
    """Character subject reference; data URI inline (preferred) or uploaded img_id."""
    if strategy == "img-id":
        return [{"type": "subject", "ref_name": "character", "img_id": _upload_img_id(char_image)}]
    return [
        {
            "type": "subject",
            "ref_name": "character",
            "image_url": llm_tools.image_data_uri(char_image),
        }
    ]


def build_audio_references(
    ref_audio: Path | None,
    vocals: Path | None = None,
    provider: str = "pixverse",
) -> list[Any]:
    """Reference audio entries for the episode (@sound, optional @vocals).

    The song segment (@sound) and - when a vocals stem is available - the
    separated vocal track (@vocals, for lip-sync) are reference audio for the
    provider; prompts mention each token to steer how the model uses it.

    PixVerse: both clips are uploaded once per file to POST /media/upload
    (ids are account-scoped, so the same client that uploads then submits)
    and returned as ``audio_media_id`` entries. VidLab: the local paths are
    returned as-is and the client adapter uploads them at submit time.

    PixVerse V7 requires every audio reference clip to be at most 30 s and
    all references together to total at most AUDIO_TOTAL_MAX_SECONDS (its own
    docs, live-verified: two ~19s clips -> 400017 "invalid param"); most
    vidlab reference models cap the same way. Both refs are cut across the
    episode's full span, so episodes longer than half the budget usually
    exceed it: log a warning with the measured durations and still submit -
    the provider's verdict is final (the user can pick shorter episodes or
    drop a reference via the --ref-vocals/--ref-audio flags).
    """
    global _UPLOADER
    clips: list[tuple[str, Path, float]] = []
    for ref_name, path in (("sound", ref_audio), ("vocals", vocals)):
        if path is None:
            continue
        clips.append((ref_name, path, ffmpeg_tools.probe_duration(path)))

    for ref_name, _path, duration in clips:
        if duration > AUDIO_TOTAL_MAX_SECONDS:
            log.warning(
                "Video: audio reference='%s' duration=%.1fs provider cap=%.0fs attempting anyway",
                ref_name,
                duration,
                AUDIO_TOTAL_MAX_SECONDS,
            )
    total = sum(duration for _name, _path, duration in clips)
    if total > AUDIO_TOTAL_MAX_SECONDS:
        detail = ", ".join(f"@{name} {duration:.1f}s" for name, _path, duration in clips)
        log.warning(
            "Video: audio references total=%.1fs detail='%s' provider cap=%.0fs attempting anyway",
            total,
            detail,
            AUDIO_TOTAL_MAX_SECONDS,
        )

    if provider in {"vidlab", "kie"}:
        # both adapters upload local files themselves at submit time (vidlab:
        # POST /v1/uploads; kie: file-stream upload); the clips ride
        # positionally under per-model names in the rewritten prompt
        # (VIDLAB_TOKEN_REPLACEMENTS / KIE_TOKEN_STYLES)
        return [str(path) for _name, path, _duration in clips]

    refs: list[dict[str, Any]] = []
    for ref_name, path, _duration in clips:
        key = str(path)
        with _UPLOAD_LOCK:  # shared with _upload_img_id: one upload per file
            cached = _AUDIO_MEDIA_ID_CACHE.get(key)
            if cached is None:
                if _UPLOADER is None:
                    from cli.pixverse import Pixverse  # local import: pixverse-only path

                    _UPLOADER = Pixverse()
                cached = _UPLOADER.upload_media_file(key)
                _AUDIO_MEDIA_ID_CACHE[key] = cached
        refs.append({"ref_name": ref_name, "audio_media_id": cached})
    return refs


def episode_vocals_clip(stem: Path, episode: str, start: float, end: float, out_dir: Path) -> Path:
    """Cut one episode's window out of the season's full-song vocals stem.

    The cut spans the episode's full [-ss start, -to end] window - no silent
    truncation: the provider's audio-duration budget is reported (as a warning)
    by build_audio_references, not applied by guessing a cut length here.

    The stem covers the whole song but a generation only needs the episode's
    own span, so the [-ss start, end] slice is cached as
    <out_dir>/<stem>-<episode>-<start>-<end>.mp3 and reused while it is newer
    than the stem. The cut window is part of the name: re-analyzed episode
    timings must not silently reuse the old slice. The name never matches
    find_vocals_stem's *-vocals glob.
    """
    clip = out_dir / f"{stem.stem}-{episode}-{start:.2f}-{end:.2f}.mp3"
    if clip.is_file() and clip.stat().st_mtime >= stem.stat().st_mtime:
        return clip
    ffmpeg_tools.ensure_available()
    ffmpeg_tools.run(
        [
            "ffmpeg",
            *ffmpeg_tools.BASE_FLAGS,
            "-y",
            "-ss",
            f"{start:.2f}",
            "-to",
            f"{end:.2f}",
            "-i",
            str(stem),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            str(clip),
        ],
        summary=f'vocals clip {episode} -> audio="{clip.name}"',
    )
    return clip


def find_vocals_stem(dirs: dict[str, Path], preferred_stem: str = "") -> Path | None:
    """The season's separated vocals stem (mp3 preferred, wav fallback).

    When *preferred_stem* is given (the current song's file stem), that exact
    `<stem>-vocals.{mp3,wav}` wins - same convention app/prompts.py applies
    for the @vocals header - because the asr dir may hold stems of an older
    song under the same name, and a plain glob would pick those alphabetically.
    Falls back to any `*-vocals` stem, then None (asr never ran).
    """
    asr_dir = dirs["asr"]
    if preferred_stem:
        for suffix in (".mp3", ".wav"):
            candidate = asr_dir / f"{preferred_stem}-vocals{suffix}"
            if candidate.is_file():
                return candidate
    for suffix in (".mp3", ".wav"):
        for candidate in sorted(asr_dir.glob(f"*-vocals{suffix}")):
            return candidate
    return None


_UPLOADER: Any = None
_IMG_ID_CACHE: dict[str, int] = {}
_AUDIO_MEDIA_ID_CACHE: dict[str, int] = {}
# worker threads check-then-act on the upload caches below; without the lock
# two workers can both miss and upload the same file twice (wasted bytes)
_UPLOAD_LOCK = threading.Lock()


def _upload_img_id(char_image: Path) -> int:
    """Upload the character image once per path; every caller shares the id."""
    global _UPLOADER
    key = str(char_image)
    with _UPLOAD_LOCK:
        cached = _IMG_ID_CACHE.get(key)
        if cached is not None:
            return cached
        from cli.pixverse import Pixverse  # local import: pixverse-only fallback path

        if _UPLOADER is None:
            _UPLOADER = Pixverse()
        img_id = _UPLOADER.upload_image_file(key)
        _IMG_ID_CACHE[key] = img_id
        return img_id


def capture_wire_request(
    dirs: dict[str, Path],
    episode: str,
    season: str,
    cfg: Any,
    prompt_body: str,
    char_image: Path,
    duration: int,
    quality: str,
    ref_audio: Path | None = None,
    vocals: Path | None = None,
) -> str:
    """Write the exact provider request as JSON next to the manifest.

    Base64 payloads (character data URIs) are replaced with a byte-count note
    so the file stays readable. Returns the file name for the manifest entry.
    """
    name = f"{season}-{episode}.request.json"
    audio_refs = build_audio_references(ref_audio, vocals, provider=cfg.provider)
    if cfg.provider == "vidlab":
        # capture records the request submit_episode ACTUALLY sends first
        # (always data-uri; the global REF_STRATEGY only tracks what logged last)
        payload = {
            "endpoint": f"{cfg.provider}.submit",
            "model": cfg.provider_model,
            "workflow": "reference-to-video",
            "prompt": _vidlab_prompt(prompt_body),
            "image": [llm_tools.stub_data_uri(ref) for ref in _vidlab_references(char_image, "data-uri")],
            **request_kwargs(cfg, duration, quality),
        }
        if audio_refs and vidlab_takes_audios(str(cfg.provider_model)):
            payload["audios"] = audio_refs
    elif cfg.provider == "kie":
        payload = {
            "endpoint": f"{cfg.provider}.submit",
            "model": cfg.provider_model,
            "workflow": "reference-to-video",
            "prompt": _kie_prompt(str(cfg.provider_model), prompt_body, ref_audio is not None, vocals is not None),
            "image": [str(char_image)],
            **request_kwargs(cfg, duration, quality),
        }
        if audio_refs:  # every validated kie model takes audio references
            payload["audios"] = audio_refs
    else:
        references: list[dict[str, Any]] = []
        for ref in build_references(char_image, "data-uri"):
            entry: dict[str, Any] = {"type": ref["type"], "ref_name": ref["ref_name"]}
            if "img_id" in ref:
                entry["img_id"] = ref["img_id"]
            if "image_url" in ref:
                entry["image_url"] = llm_tools.stub_data_uri(ref["image_url"])
            references.append(entry)
        payload = {
            "endpoint": f"{cfg.provider}.submit",
            "model": cfg.provider_model,
            "workflow": "reference-to-video",
            "prompt": prompt_body,
            "image_references": references,
            **request_kwargs(cfg, duration, quality),
        }
        if audio_refs:
            payload["audio_references"] = audio_refs
    path = dirs["video"] / name
    config.save_json(path, payload)
    return name


def _stub_data_uris(value: Any) -> Any:
    """Replace data: URIs with a byte-count note so JSON stays readable."""
    if isinstance(value, str):
        if not value.startswith("data:"):
            return value
        head, _, data = value.partition(",")
        try:
            decoded = len(base64.b64decode(data))
        except (ValueError, TypeError):
            return value
        return f"{head},<{decoded} bytes - b64 omitted>"
    if isinstance(value, list):
        return [_stub_data_uris(item) for item in value]
    if isinstance(value, dict):
        return {key: _stub_data_uris(item) for key, item in value.items()}
    return value


def capture_wire_response(
    dirs: dict[str, Path],
    episode: str,
    season: str,
    response: Any,
) -> str:
    """Write the provider response (request id, status, raw payload) as JSON.

    Base64 payloads inside the payload are stubbed like in the request file.
    Returns the file name for the manifest entry.
    """
    name = f"{season}-{episode}.response.json"
    payload = _stub_data_uris(
        {
            "request_id": response.request_id,
            "status": response.status,
            "error": response.error,
            "fail_code": response.fail_code,
            "media_url": _stub_data_uris(response.media_url),
            "result": _stub_data_uris(response.result),
            "raw_response": _stub_data_uris(response.raw_response),
        }
    )
    path = dirs["video"] / name
    config.save_json(path, payload)
    return name


def backfill_wire_responses(dirs: dict[str, Path], season: str) -> Manifest:
    """Rebuild response sidecars for episodes recorded before wire_response existed.

    The manifest keeps request_id / status / url / credits / error for every
    finished entry, so the response the UI shows can be reconstructed from it
    without regenerating the video. Entries that already have a response file
    are left untouched. Returns the (updated) manifest.
    """
    try:
        manifest = load_manifest(dirs)
    except ConfigError:
        return Manifest()  # corrupt manifest: status endpoint degrades on its own
    changed = False
    for episode, entry in sorted(manifest.entries.items()):
        if entry.status not in ("completed", "failed"):
            continue
        name = f"{season}-{episode}.response.json"
        path = dirs["video"] / name
        if path.is_file():
            entry.wire_response = name
            changed = True
            continue
        if entry.request_id is None:
            # never went through the provider API (hand-sorted import): nothing
            # to reconstruct, and the manifest keeps wire_response empty so the
            # UI does not offer a viewer for it
            continue
        payload = {
            "request_id": entry.request_id,
            "status": entry.status,
            "error": entry.error,
            "fail_code": None,
            "media_url": [entry.url] if entry.url else [],
            "credits": entry.credits,
            "provider": entry.provider,
            "model": entry.model,
            "captured_at": entry.finished_at,
            "raw_response": None,
            "note": "reconstructed from manifest.json - recorded before wire capture",
        }
        config.save_json(path, payload)
        entry.wire_response = name
        changed = True
        log.info("Video: episode='%s' backfilled wire response='%s'", episode, name)
    if changed:
        save_manifest(dirs, manifest)
    return manifest


def request_kwargs(cfg: Any, duration: int, quality: str) -> dict[str, Any]:
    """Kwargs merged into the provider submit body (single source of truth)."""
    provider = str(cfg.provider)
    story = getattr(cfg, "mode", "audio") == "story"
    if provider == "kie":
        # each kie model names its output preset and aspect field differently
        # (pixverse v7: quality; muse: ratio); the audio-switch field only
        # exists on some (muse/kling-4.0 always generate sound - audio seasons
        # must leave it out to render at all)
        from cli.kie import MODEL_LIMITS  # local import: kie-only caps lookup

        caps = MODEL_LIMITS.get(str(getattr(cfg, "provider_model", "")).lower())
        if caps is None:
            # unvalidated models: only the shared params ride; the provider
            # rejects whatever its schema does not take
            return {"duration": duration, "quality": quality, "aspect_ratio": cfg.aspect_ratio}
        kwargs: dict[str, Any] = {
            "duration": duration,
            caps.preset_field: quality,
            caps.aspect_field: cfg.aspect_ratio,
        }
        # audio seasons reattach the song segment in 7b (finalize) and never
        # need provider audio; story seasons have no song to reattach, so the
        # provider's generated audio IS the soundtrack and is preserved.
        if caps.audio_switch:
            kwargs[caps.audio_switch] = story
        return kwargs
    # pixverse names the output preset `quality`, vidlab names it `resolution`
    vidlab = provider == "vidlab"
    preset_key = "resolution" if vidlab else "quality"
    kwargs = {
        "duration": duration,
        preset_key: quality,
        "aspect_ratio": cfg.aspect_ratio,
    }
    if vidlab:
        if story:
            kwargs["generate_audio"] = True
    else:
        kwargs["generate_audio"] = story
    return kwargs


def vidlab_takes_audios(model: str) -> bool:
    """True when the vidlab model's validated caps take audio references.

    Models without audio-reference fields (kling-4.0) would have the refs
    dropped by the client adapter anyway; skipping them here keeps the
    request-capture sidecar truthful and avoids the upload work.
    """
    from cli.vidlab import MODEL_LIMITS

    caps = MODEL_LIMITS.get(model.lower())
    return caps is None or caps.max_audios > 0


def _vidlab_prompt(prompt_body: str) -> str:
    """Rewrite @character/@sound/@vocals to vidlab's positional reference names."""
    for token, replacement in VIDLAB_TOKEN_REPLACEMENTS:
        prompt_body = prompt_body.replace(token, replacement)
    return prompt_body


def _kie_prompt(model: str, prompt_body: str, has_sound: bool, has_vocals: bool) -> str:
    """Rewrite @character/@sound/@vocals for the selected KIE model.

    Audio slots are numbered positionally over the references actually sent
    (song segment first, vocals second). Models without a validated style
    (KIE_TOKEN_STYLES/cli.kie.MODEL_LIMITS) keep the prompt untouched.
    """
    from cli.kie import MODEL_LIMITS  # local import: kie-only style lookup

    model = model.lower()
    if model not in KIE_TOKEN_STYLES or MODEL_LIMITS.get(model) is None:
        return prompt_body
    character, audio_pattern = KIE_TOKEN_STYLES[model]
    prompt_body = prompt_body.replace("@character", character)
    slots = [token for token, present in (("@sound", has_sound), ("@vocals", has_vocals)) if present]
    for index, token in enumerate(slots):
        if audio_pattern is None:
            ordinal = ("first", "second", "third")[index] if index < 3 else str(index + 1)
            replacement = f"the {ordinal} reference audio"
        else:
            replacement = audio_pattern.format(index + 1)
        prompt_body = prompt_body.replace(token, replacement)
    return prompt_body


def _vidlab_references(char_image: Path, strategy: str) -> list[str]:
    """Character reference for the vidlab adapter: data URI inline (preferred),
    or the local path on the fallback strategy - the adapter uploads it."""
    if strategy == "img-id":
        return [str(char_image)]
    return [llm_tools.image_data_uri(char_image)]


def _is_busy_error(exc: Exception) -> bool:
    """True for provider concurrency-limit errors (HTTP 429, PixVerse ErrCode 500044).

    PixVerse reports busy codes after an HTTP 200 body, so the client library's
    own retry loop (which only sees HTTP statuses) lets them through; a busy
    error is a transient account-slot problem, not a request problem.
    """
    from cli.core import HttpProviderError

    return isinstance(exc, HttpProviderError) and exc.status_code == 429


def _submit_with_refs(
    adapter: Any,
    cfg: Any,
    prompt_body: str,
    char_image: Path,
    strategy: str,
    duration: int,
    quality: str,
    ref_audio: Path | None = None,
    vocals: Path | None = None,
) -> Any:
    """Submit with one reference strategy, retrying concurrency-limit errors.

    Backs off exponentially (jittered, capped) while the provider reports its
    concurrent-generation limit; any other exception propagates immediately.
    """
    base_kwargs = request_kwargs(cfg, duration, quality)
    audio_refs = build_audio_references(ref_audio, vocals, provider=cfg.provider)
    if cfg.provider == "vidlab":
        prompt = _vidlab_prompt(prompt_body)
        media_kwargs: dict[str, Any] = {"image": _vidlab_references(char_image, strategy)}
        if audio_refs and vidlab_takes_audios(str(cfg.provider_model)):
            base_kwargs["audios"] = audio_refs
    elif cfg.provider == "kie":
        # kie references must be public URLs: the adapter uploads the local
        # files itself (file-stream upload) and cites them positionally under
        # per-model names (cli.kie.MODEL_LIMITS + KIE_TOKEN_STYLES)
        prompt = _kie_prompt(str(cfg.provider_model), prompt_body, ref_audio is not None, vocals is not None)
        media_kwargs = {"image": [str(char_image)]}
        if audio_refs:
            base_kwargs["audios"] = audio_refs
    else:
        prompt = prompt_body
        media_kwargs = {"image_references": build_references(char_image, strategy)}
        if audio_refs:
            base_kwargs["audio_references"] = audio_refs
    delay = SUBMIT_RETRY_MIN_DELAY
    for attempt in range(1, SUBMIT_MAX_ATTEMPTS + 1):
        try:
            return adapter.submit(
                model=cfg.provider_model,
                prompt=prompt,
                workflow="reference-to-video",
                **media_kwargs,
                **base_kwargs,
            )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            if not _is_busy_error(exc) or attempt == SUBMIT_MAX_ATTEMPTS:
                raise
            wait = min(delay, SUBMIT_RETRY_MAX_DELAY) + random.uniform(0.0, delay * 0.25)
            log.warning(
                "Video: provider busy error='%.100s' waiting=%.0fs attempt=%d/%d",
                exc,
                wait,
                attempt,
                SUBMIT_MAX_ATTEMPTS - 1,
            )
            time.sleep(wait)
            delay *= 2
    raise RuntimeError("unreachable: submit retry loop exited without result")


def submit_episode(
    adapter: Any,
    cfg: Any,
    prompt_body: str,
    char_image: Path,
    duration: int,
    quality: str,
    ref_audio: Path | None = None,
    vocals: Path | None = None,
) -> Any:
    """One reference-to-video submit; data URI first, upload fallback once on provider error.

    Concurrency-limit (429) errors are retried with backoff under the same
    strategy - they say nothing about the reference format. Poll timeouts are
    re-raised: the task was accepted (and paid for), so re-submitting would
    double-spend credits and orphan the first render.
    """
    try:
        return _submit_with_refs(
            adapter,
            cfg,
            prompt_body,
            char_image,
            "data-uri",
            duration,
            quality,
            ref_audio,
            vocals,
        )
    except TimeoutError:
        # accepted server-side; polling timed out - never re-submit
        raise
    # provider rejects data URI refs -> upload once
    # pylint: disable-next=broad-exception-caught
    except Exception as exc:
        if _is_busy_error(exc):
            raise
        # provider errors can embed the whole request (the base64 data URI is
        # megabytes); keep only the error type and message head.
        log.warning(
            "Video: data-URI reference rejected error='%s: %.120s'; retrying with uploaded reference",
            type(exc).__name__,
            str(exc),
        )
        result = _submit_with_refs(
            adapter,
            cfg,
            prompt_body,
            char_image,
            "img-id",
            duration,
            quality,
            ref_audio,
            vocals,
        )
        global REF_STRATEGY
        REF_STRATEGY = "img-id"  # only stick after the retry actually succeeded
        return result


def find_segment(audio_dir: Path, episode: str, episodes: list[dict[str, Any]]) -> Path | None:
    """Locate the episode's extracted mp3 segment from episodes.json."""
    for entry in episodes:
        if entry.get("id") != episode:
            continue
        name = str(entry.get("file", ""))
        if name:
            candidate = audio_dir / name
            if candidate.is_file():
                return candidate
            log.warning("Video: episode='%s' segment missing file='%s'", episode, candidate)
            return None
    # fall back to the eNN- prefix glob when episodes.json lacks the file
    matches = sorted(audio_dir.glob(f"{episode}-*.mp3"))
    return matches[0] if matches else None


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


@dataclass
class EpisodeJob:
    """One episode planned for generation (see plan_jobs)."""

    episode: str
    prompt_file: Path
    force: bool


def plan_jobs(
    targets: list[str],
    manifest: Manifest,
    prompt_dir: Path,
    cfg: Any,
    dirs: dict[str, Path],
    preview: bool,
    force: bool,
) -> tuple[list[EpisodeJob], int]:
    """Decide per episode what to generate; returns (jobs, failure count).

    Sequential planning only (no provider calls): skips up-to-date entries and
    flags episodes needing generation. The local post-processing (re-mux,
    compress, concatenate) is the finalize workflow's job (app/finalize.py),
    so a completed entry with a surviving raw render skips the provider even
    when its finalized file is missing.
    """
    jobs: list[EpisodeJob] = []
    failures = 0
    for episode in targets:
        entry = manifest.entry(episode)
        sha_source = prompt_dir / f"{cfg.season}-{episode}.txt"
        if not sha_source.is_file():
            failures += 1
            log.error("Video: episode='%s' no prompt file='%s'", episode, sha_source.name)
            continue
        sha = prompt_sha256(sha_source)
        # a 480p preview doesn't count as the final render; regenerate on the
        # full run (a cached 480p preview must be re-rendered even when not forced)
        preview_stale = entry.status == "completed" and entry.preview and not preview
        # a completed entry whose artifact was deleted (or whose file field is
        # empty) must also regenerate, not skip
        missing_render = entry.status == "completed" and not entry_is_current(entry, sha, dirs)
        if not force and not preview_stale and not missing_render and (entry_is_current(entry, sha, dirs) or not needs_generation(entry, sha)):
            log.info("Video: episode='%s' up to date (skip)", episode)
            continue
        jobs.append(EpisodeJob(episode, sha_source, force=force or preview_stale or missing_render))
    return jobs, failures


def run_episode(
    adapter: Any,
    cfg: Any,
    dirs: dict[str, Path],
    manifest: Manifest,
    episode: str,
    prompt_file: Path,
    char_image: Path,
    episodes: list[dict[str, Any]],
    preview: bool,
    force: bool,
    ref_audio: bool = False,
    vocals: Path | None = None,
) -> bool:
    """Generate one episode's render; returns True on success.

    The local post-processing (7b re-mux, 7c compress) is the finalize
    workflow's job: a generated entry keeps compress="pending" until then.
    """
    entry = manifest.entry(episode)
    sha = prompt_sha256(prompt_file)
    # the sha an interrupted render was made from: adopting its raw file is only
    # correct while the prompt has not changed underneath it
    prior_sha = entry.prompt_sha256
    stale = needs_generation(entry, sha)
    entry.provider = cfg.provider
    entry.model = cfg.provider_model
    entry.prompt_file = prompt_file.name
    entry.prompt_sha256 = sha
    segment = find_segment(dirs["audio"], episode, episodes)
    entry.music_segment = segment.name if segment else ""
    entry.started_at = _iso_now()
    entry.error = ""

    from app.prompts import prompt_body_text, sound_direction_note

    # the sound-direction note steers the provider-generated soundtrack of a
    # story season; it rides on the request body, not the prompt file (whose
    # sha is compared against the manifest)
    body = prompt_body_text(prompt_file) + sound_direction_note(cfg)
    source = [e for e in episodes if e.get("id") == episode]
    duration = episode_video_duration(source, cfg)
    quality = PREVIEW_QUALITY if preview else cfg.resolution

    # trim the full-song vocals stem down to this episode's full window; the
    # provider's audio-duration budget is reported by build_audio_references
    # (without numeric start/end the whole stem goes, blowing that budget)
    vocal_clip: Path | None = None
    if vocals is not None:
        if source and all(isinstance(source[0].get(k), (int, float)) for k in ("start", "end")):
            vocal_clip = episode_vocals_clip(
                vocals,
                episode,
                float(source[0]["start"]),
                float(source[0]["end"]),
                dirs["asr"],
            )
        else:
            log.warning("Video: episode='%s' no numeric start/end; using the full vocals stem", episode)
            vocal_clip = vocals

    # an earlier run may have generated this episode but died before marking
    # it completed (an unexpected error after the raw file was written): adopt
    # that raw render instead of re-spending credits on a fresh generation
    raw_path = dirs[RAW_DIR] / video_name(cfg, episode)
    adopt_raw = not force and entry.status == "pending" and entry.request_id is not None and entry.preview == preview and prior_sha == sha and raw_path.is_file()
    if adopt_raw:
        entry.file = raw_path.name
        entry.status = "completed"
        entry.finished_at = _iso_now()
        log.info("Video: episode='%s' adopting raw render from an interrupted run", episode)

    if (force or stale) and not adopt_raw:
        entry.status = "pending"
        # ref audio rides along as a reference audio (@sound) plus the
        # episode's vocals clip (@vocals, lip-sync); missing ones skip it
        # gracefully.
        ref_path = segment if ref_audio else None
        if ref_audio and ref_path is None:
            log.warning("Video: episode='%s' ref audio requested but no segment exists", episode)
        try:
            # capture first so the manifest names the request even on failure;
            # it shares build_audio_references, so an over-budget audio
            # reference warns here too - the provider's verdict lands in
            # entry.error either way
            entry.wire_request = capture_wire_request(
                dirs,
                episode,
                cfg.season,
                cfg,
                body,
                char_image,
                duration,
                quality,
                ref_path,
                vocal_clip,
            )
            generation_start = time.monotonic()
            response = submit_episode(adapter, cfg, body, char_image, duration, quality, ref_path, vocal_clip)
        # provider exceptions are per-episode failures
        # pylint: disable-next=broad-exception-caught
        except Exception as exc:
            entry.status = "failed"
            entry.error = str(exc)
            log.error("Video: episode='%s' generation failed error='%s'", episode, exc)
            save_manifest(dirs, manifest)
            return False
        entry.request_id = response.request_id
        urls = response.media_urls
        entry.url = urls[0] if urls else None
        credits_used = _extract_credits(response)
        if credits_used is not None:
            entry.credits = credits_used
        entry.wire_response = capture_wire_response(dirs, episode, cfg.season, response)
        if response.status != "completed" or not response.bytes:
            entry.status = "failed"
            entry.error = response.error_summary() if not response.bytes else "provider status: " + str(response.status)
            log.error("Video: episode='%s' error='%s'", episode, entry.error)
            save_manifest(dirs, manifest)
            return False
        raw_name = video_name(cfg, episode)
        (dirs[RAW_DIR] / raw_name).write_bytes(response.bytes[0])
        entry.file = raw_name
        entry.status = "completed"
        entry.finished_at = _iso_now()
        entry.preview = preview  # reflect the quality mode used for this render
        log.info(
            "Video: episode='%s' time=%.3f generated id='%s' credits=%s estimate=%.0f ref strategy='%s'",
            episode,
            time.monotonic() - generation_start,
            entry.request_id,
            entry.credits,
            entry.credits if entry.credits is not None else 1.0,
            REF_STRATEGY,
        )
    save_manifest(dirs, manifest)
    return entry.status == "completed"


def run_local_episode(
    cfg: Any,
    dirs: dict[str, Path],
    manifest: Manifest,
    episode: str,
    prompt_file: Path,
    char_image: Path,
    episodes: list[dict[str, Any]],
    preview: bool,
    force: bool,
    serve: Any = None,
) -> bool:
    """Local-backend generation: render one episode with tela.

    Same manifest bookkeeping as the online run_episode path, minus the
    provider adapter: the command (or the serve job payload) is captured as
    the wire-request sidecar, then the episode renders on this machine - via
    a `tela serve` job when `serve` is given (the default sub-mode), or via a
    direct `tela render` process otherwise. Returns True on success.
    """
    entry = manifest.entry(episode)
    sha = prompt_sha256(prompt_file)
    # see run_episode: an adopted render is only valid for the prompt it was
    # rendered from
    prior_sha = entry.prompt_sha256
    stale = needs_generation(entry, sha)
    entry.provider = tela.TELA_PROVIDER
    entry.model = cfg.tela_checkpoint
    entry.prompt_file = prompt_file.name
    entry.prompt_sha256 = sha
    segment = find_segment(dirs["audio"], episode, episodes)
    entry.music_segment = segment.name if segment else ""
    entry.started_at = _iso_now()
    entry.error = ""

    from app.prompts import prompt_body_text, sound_direction_note

    # the sound-direction note rides on the render prompt (tela reads its
    # prompt off disk), so the merged body goes to a per-episode sidecar - the
    # sha the manifest compares stays the prompt file's own bytes
    body = prompt_body_text(prompt_file) + sound_direction_note(cfg)
    render_prompt = dirs["video"] / f"{cfg.season}-{episode}.render.txt"
    render_prompt.write_text(body, encoding="utf-8")

    source = [e for e in episodes if e.get("id") == episode]
    duration = episode_video_duration(source, cfg)

    raw_path = dirs[RAW_DIR] / video_name(cfg, episode)
    # an earlier local run may have written the render but died before marking
    # it completed: adopt that file instead of rendering again
    interrupted = not force and entry.status == "pending" and entry.wire_request and entry.preview == preview
    if interrupted and prior_sha == sha and raw_path.is_file():
        entry.file = raw_path.name
        entry.status = "completed"
        entry.finished_at = _iso_now()
        log.info("Video: episode='%s' adopting raw render from an interrupted run", episode)
        save_manifest(dirs, manifest)
        return True

    if force or stale:
        entry.status = "pending"
        # a local re-render replaces the previous provider identity: a stale
        # request_id / url / credits beside provider "tela" would make
        # backfill_wire_responses synthesize a provider response for what was
        # actually a tela render
        entry.request_id = None
        entry.url = None
        entry.credits = None
        entry.wire_response = ""
        entry.wire_request = f"{cfg.season}-{episode}.request.json"
        request_path = dirs["video"] / entry.wire_request
        generation_start = time.monotonic()
        try:
            if serve is not None:
                # serve sub-mode: submit this episode as an HTTP job
                job = serve.prepare_episode(render_prompt, char_image, raw_path, duration, preview)
                config.save_json(request_path, job.sidecar)
                serve.run_episode(episode, job)
            else:
                cmd = tela.build_render_command(cfg, render_prompt, char_image, raw_path, duration, preview)
                config.save_json(
                    request_path,
                    {"endpoint": "tela render", "command": tela.command_text(cmd), "argv": cmd},
                )
                tela.render(cmd, episode)
        # local render failures are per-episode failures, like provider errors
        # pylint: disable-next=broad-exception-caught
        except Exception as exc:
            entry.status = "failed"
            entry.error = str(exc)
            log.error("Video: episode='%s' local render failed error='%s'", episode, exc)
            save_manifest(dirs, manifest)
            return False
        if not raw_path.is_file():
            entry.status = "failed"
            entry.error = f"tela exited 0 but wrote no output: {raw_path.name}"
            log.error("Video: episode='%s' error='%s'", episode, entry.error)
            save_manifest(dirs, manifest)
            return False
        entry.file = raw_path.name
        entry.status = "completed"
        entry.finished_at = _iso_now()
        entry.preview = preview
        log.info("Video: episode='%s' time=%.3f generated locally (tela)", episode, time.monotonic() - generation_start)
    save_manifest(dirs, manifest)
    return entry.status == "completed"


def _extract_credits(response: Any) -> float | None:
    for payload in (response.result, response.raw_response):
        if isinstance(payload, dict):
            for key in ("credits", "creditsUsed", "cost"):
                value = payload.get(key)
                if isinstance(value, (int, float)):
                    return float(value)
    return None


def video(
    root: Path,
    account: str,
    season: str,
    force: bool,
    preview: bool,
    episodes_filter: str,
    ref_audio: bool | None = None,
    ref_vocals: bool = True,
) -> int:
    cfg = load_season_config(root, account, config.validate_season(season))
    # local backend (docs/PLAN-10.md): render with the tela binary instead of
    # the client submodule's provider API
    local = tela.is_local(cfg)
    # story seasons have no song/vocals stems to reference
    story = getattr(cfg, "mode", "audio") == "story"
    if local:
        tela.warn_if_missing(cfg)
    # project-level ffmpeg path + codec settings apply process-wide (the
    # vocals-clip cuts and the finalize workflow's 7c check use them)
    project_cfg = config.load_project_config(root)
    ffmpeg_tools.set_tool_path(project_cfg.ffmpeg_path)
    ffmpeg_tools.set_codecs(project_cfg.codecs)
    set_codec(project_cfg.codecs.codec)
    # CLI flag wins over the season config (`ref_audio` in config.json); with
    # neither, reference audio stays off.
    ref_audio_on: bool = cfg.ref_audio if ref_audio is None else ref_audio
    if story:
        # no song segment exists to attach: leaving ref audio on would submit
        # a video request whose prompt dangles a "@sound" reference
        ref_audio_on = False
    dirs = season_dirs(root, account, cfg.season)
    episodes_path = dirs["analysis"] / "episodes.json"
    if not episodes_path.is_file():
        msg = f"{episodes_path}: not found (run analyze first)"
        raise ConfigError(msg)
    episodes = json.loads(episodes_path.read_text(encoding="utf-8"))["episodes"]

    prompt_dir = dirs["prompt"]
    prompt_files = sorted(prompt_dir.glob(f"{cfg.season}-e*.txt"))
    prompt_files = [p for p in prompt_files if not p.name.endswith(".caption.txt")]
    if not prompt_files:
        msg = f"no prompt files in {prompt_dir} (run prompts first)"
        raise ConfigError(msg)
    if len(prompt_files) > cfg.episode_count:
        msg = f"{len(prompt_files)} prompt files exceed episode_count {cfg.episode_count} (partially deleted season?)"
        raise ConfigError(msg)

    selected = parse_episodes_filter(episodes_filter) if episodes_filter else None
    ids = [str(entry.get("id")) for entry in episodes]
    targets = selected or ids
    unknown = [ep for ep in targets if ep not in ids]
    if unknown:
        msg = f"episodes {', '.join(unknown)} not in episodes.json"
        raise ConfigError(msg)
    if preview and selected:
        raise ConfigError("--preview and --episodes conflict (preview always targets e01)")
    if preview:
        log.info("Video: preview mode episode='%s' quality='%s'", PREVIEW_EPISODE, PREVIEW_QUALITY)
        targets = [PREVIEW_EPISODE]

    # one progress step per target episode; up-to-date skips and failures
    # advance the bar too, so the run always reaches its total
    steps = len(targets)
    done = 0
    progress.begin(steps, "video")

    dirs[RAW_DIR].mkdir(parents=True, exist_ok=True)
    char_image = find_char_images(dirs["image"])[0]
    manifest = load_manifest(dirs)
    vocals = None if (story or local) else (find_vocals_stem(dirs, Path(cfg.song_file).stem) if ref_vocals else None)
    if ref_vocals and not story and not local and vocals is None:
        log.info("Video: ref-vocals requested but no vocals stem found; run asr first; skipping")
    if local and ref_audio_on:
        # ref-vocals defaults on, so keying this off it would log on every
        # single local run regardless of what the user asked for
        log.info("Video: local backend reference-audio options do not apply; ignored")

    client_pkg: Any = None
    if not local:
        import cli as client_pkg

        # importing cli pulls in the client's copy of the submodule logger module
        # (srv.logger), which self-installs its own 'aiventra' console handler and
        # would double-render client log lines under `serve`; adopt it here so the
        # app's handlers are the only sink (also covers the reverse order)
        from app.madmom import _adopt_aiventra_log

        _adopt_aiventra_log()

    jobs, failures = plan_jobs(targets, manifest, prompt_dir, cfg, dirs, preview, force)
    # worker threads of the pool below are not the run thread, so the run id
    # is captured once and shared with every job via closure
    run_id = progress.current()

    def _aborting() -> bool:
        return run_id is not None and progress.cancelled(run_id)

    # a cancelled run skips the provider entirely; the remaining episodes
    # still report their share of the step count
    if _aborting():
        for episode in targets:
            done += 1
            progress.report(done, steps, f"{episode} cancelled")
        return 0
    done_lock = threading.Lock()
    job_eps = {job.episode for job in jobs}
    for episode in targets:
        if episode not in job_eps:
            done += 1
            progress.report(done, steps, f"{episode} up to date")
    if jobs:
        # contention check (docs/PLAN-10.md): local LLM endpoint + local
        # render backend means one box shares its memory between both -> ask
        # the LLM server to unload its weights right before the render step
        if local:
            llm_tools.unload_if_local(project_cfg.llm, "the video render step")
        # local backend renders on a single GPU: one episode at a time
        workers = 1 if local else min(MAX_WORKERS, len(jobs))
        if local:
            log.info("Video: rendering episodes=%d locally with tela (serial)", len(jobs))
        else:
            log.info(
                "Video: generating episodes=%d in parallel workers=%d",
                len(jobs),
                workers,
            )

        # serve sub-mode (the local default): boot one `tela serve` daemon for
        # the whole batch; every episode posts a job to it instead of running
        # its own `tela render` process, and the daemon shuts down after the
        # last episode
        serve_server: Any = None
        if local and getattr(cfg, "tela_mode", "serve") == "serve":
            serve_server = tela.ServeServer(cfg)
            try:
                serve_server.start()
            except Exception:
                # a daemon that dies at boot must not leak its client/log handle:
                # the `finally` below only protects an already-started server
                serve_server.close()
                raise

        def run_job(job: EpisodeJob) -> bool:
            nonlocal done
            # pool workers are NOT the run thread: rename them to the run tag
            # so their progress reports and log lines are attributed to this
            # run (progress.report and the server's run-log filter both key on
            # the thread name). Without this the per-episode reports never
            # reached the UI - the bar sat at 0/N for the whole video workflow.
            if run_id is not None:
                threading.current_thread().name = f"run-{run_id}"
            # pool threads start with a fresh context: re-tag the project so
            # every log line from this worker says which project it renders
            set_project(f"{cfg.account}/{cfg.season}")
            # cancelled run: skip the generator call, count the episode as done
            if _aborting():
                with done_lock:
                    done += 1
                    progress.report(done, steps, f"{job.episode} cancelled")
                return False
            ok = False
            try:
                if local:
                    # the local backend is the only one whose tool reports
                    # progress INSIDE an episode: name this episode as the
                    # detail step and clear the previous one's fraction, so the
                    # UI's per-episode row tracks the render that is running
                    progress.set_detail(0.0, job.episode)
                    ok = run_local_episode(
                        cfg,
                        dirs,
                        manifest,
                        job.episode,
                        job.prompt_file,
                        char_image,
                        episodes,
                        preview,
                        job.force,
                        serve=serve_server,
                    )
                else:
                    # one adapter per worker: provider clients poll inline and
                    # are not safe to share across threads.
                    adapter = client_pkg.Client(cfg.provider)
                    try:
                        ok = run_episode(
                            adapter,
                            cfg,
                            dirs,
                            manifest,
                            job.episode,
                            job.prompt_file,
                            char_image,
                            episodes,
                            preview,
                            force=job.force,
                            ref_audio=ref_audio_on,
                            vocals=vocals,
                        )
                    finally:
                        adapter.close()
            # one bad episode must not abort the season: an unexpected error
            # counts as a per-episode failure like the provider-error path;
            # the traceback is the point of an "unexpected" failure, so render
            # it and record it on the manifest line
            # pylint: disable-next=broad-exception-caught
            except Exception as exc:
                manifest.entry(job.episode).error = str(exc)
                log.error("Video: episode='%s' unexpected failure error='%s'", job.episode, exc, exc_info=True)
                save_manifest(dirs, manifest)
            finally:
                with done_lock:
                    done += 1
                    progress.report(done, steps, f"{job.episode} {'done' if ok else 'failed'}")
            return ok

        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(run_job, jobs))
            failures += sum(1 for ok in results if not ok)
        finally:
            if serve_server is not None:
                serve_server.close()  # never leak the serve daemon on an abort
            if client_pkg is not None:
                client_pkg.Client.close_all()  # never leak clients on an abort
    if _aborting():
        # an aborted run is not a failure: the server already recorded the
        # cancellation, and the provider work stopped at the next checkpoint
        log.info("Video: run cancelled; generation stopped")
        return 0
    if failures:
        log.error("Video: failed episodes=%d/%d", failures, len(targets))
        return 1
    if not jobs:
        # every episode was already up to date: nothing was rendered
        return config.EXIT_REUSED
    log.info("Video: generation done; run finalize to mux/compress/concat")
    return 0


def maybe_concat_full(
    cfg: Any,
    dirs: dict[str, Path],
    manifest: Manifest,
    episodes: list[dict[str, Any]],
    preview: bool,
    force: bool,
) -> bool:
    """Build <season>-full.mp4 from the finished episode videos (7d).

    The concat carries each episode's own (segment-trimmed) audio; afterwards the
    original song track replaces it, so the full video plays the undistorted
    song from t=0 instead of drifted per-episode snippets (-shortest trims the
    song tail past the video end).

    Skipped in preview mode. Idempotent: regenerated when any episode video or
    the song is newer than the full file (or --force). Failures are logged but
    do not fail the season - a later run retries. Returns whether the build
    was attempted (False = preview / missing parts / up-to-date skip).
    """
    if preview:
        return False
    full = dirs["video"] / full_name(cfg)
    # story seasons carry no song track: the full video keeps its episode audio
    song = dirs["audio"] / cfg.song_file if cfg.song_file else None
    parts: list[Path] = []
    for entry in episodes:
        ep = str(entry.get("id", ""))
        line = manifest.entries.get(ep)
        name = line.file if line and line.file else video_name(cfg, ep)
        part = dirs["video"] / name
        if part.is_file():
            parts.append(part)
        else:
            log.warning("Video: skipping concat episode='%s' missing video='%s'", ep, name)
    if len(parts) < len(episodes):
        return False
    fresh_sources = [*parts, song] if song is not None and song.is_file() else parts
    if full.is_file() and not force and full.stat().st_mtime >= _latest_mtime(fresh_sources):
        log.info("Video: full video up to date video='%s'", full.name)
        return False
    try:
        ffmpeg_tools.concat_videos(parts, full)
        if song is not None:
            overlay_song_audio(full, song)
    except ffmpeg_tools.FfmpegError as exc:
        # a fresh-but-unoverlaid full would pass the next run's mtime freshness
        # check, so the failed song overlay would never be retried
        full.unlink(missing_ok=True)
        log.warning("Video: full video build failed video='%s' error='%s'", full.name, exc)
    return True


def overlay_song_audio(full: Path, song: Path) -> None:
    """Replace the full video's audio with the original song track (7d).

    Muxes through a temp file and replaces on success; -shortest trims the song
    to the video length (episode videos are provider-capped, shorter than the song).
    """
    if not song.is_file():
        log.warning("Video: full video keeps episode audio song missing file='%s'", song.name)
        return
    tmp = full.with_name(full.name + ".song.mp4")
    ffmpeg_tools.mux_audio(full, song, tmp)
    tmp.replace(full)
    log.info("Video: full video audio video='%s' song='%s'", full.name, song.name)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials video", description="Generate episode videos with the provider")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--preview", action="store_true", help="e01 only at 480p")
    parser.add_argument("--episodes", default="", help="comma-separated episode filter (e01,e03)")
    parser.add_argument("--force", action="store_true", help="redo completed entries")
    parser.add_argument(
        "--ref-audio",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="send each episode's song segment as a reference audio (default: season config)",
    )
    parser.add_argument(
        "--ref-vocals",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=("upload the episode slice of the vocals stem for lip-syncing (default: on; skipped when no stem exists)"),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return video(
            Path(args.project_root),
            args.account,
            args.season,
            bool(args.force),
            bool(args.preview),
            str(args.episodes),
            ref_audio=args.ref_audio,
            ref_vocals=bool(args.ref_vocals),
        )
    except (ConfigError, ffmpeg_tools.FfmpegError, ValueError) as exc:
        log.error("Video: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
