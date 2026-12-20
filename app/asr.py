"""Workflow 3 - audio ASR (docs/PLAN-2.md phase B).

demucs separates vocals to a downsampled 16 kHz mono wav, qwen3-asr transcribes
with the genre best-guessed in PLAN-1, optional forced alignment. Idempotent.
Run: `python -m app.asr` or `socials asr`. The asr stack (lyrics[asr]) is a
required dependency; it is imported directly, never shelled out. All heavy
imports (torch/demucs/qwen) stay inside function bodies so other workflows and
the server never load torch unless an asr step actually runs.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from app import config, timing

if TYPE_CHECKING:
    import torch  # ty: ignore[import-not-found] # pyrefly: ignore[missing-import]
from app import ffmpeg as ffmpeg_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log

VOCALS_SR = 16000  # 16 kHz mono wav: lossless for ASR, small (PLAN-2 decision)


def detect_device(requested: str = "") -> str:
    """Resolve torch device: explicit --device wins, else cuda if available."""
    if requested:
        return requested
    import torch  # ty: ignore[import-not-found] # pyrefly: ignore[missing-import]

    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def load_insight_genre(analysis_dir: Path) -> str:
    """Best-guess genre from insights.json; 'auto' when absent or unset."""
    path = analysis_dir / "insights.json"
    if not path.is_file():
        log.info('no insights.json in dir="%s"; using genre "auto"', analysis_dir)
        return "auto"
    insights = json.loads(path.read_text(encoding="utf-8"))
    genre = str(insights.get("genre", "") or "auto")
    return genre


def separate_vocals(song: Path, vocals: Path, device: str, compile_model: bool) -> Path:
    """demucs -> 16 kHz mono vocals wav; cached when the file already exists."""
    import torch  # ty: ignore[import-not-found] # pyrefly: ignore[missing-import]
    from src.split import Demucs

    if vocals.is_file():
        log.info('skip vocals separation (exists): file="%s"', vocals)
        return vocals
    log.info(
        "demucs separating vocals (device=%s, model first init may download weights)...", device
    )
    splitter = Demucs(
        _device=torch.device(device),
        _sr=VOCALS_SR,
        _mono=True,
        _compile=compile_model,
    )
    result = splitter(str(song))  # library expects a path string, not Path
    for stem in result:
        if stem["type"] == "vocals":
            waveform = cast("torch.Tensor", stem["waveform"])  # dict values are object-typed
            sr = VOCALS_SR  # demucs resamples to target_sr; keep the known value typed
            splitter.save(str(vocals), waveform, sr, mode="wav")
            log.info('vocals saved: file="%s" sample_rate=%d', vocals, sr)
            return vocals
    msg = f"demucs produced no vocals stem; got {[s['type'] for s in result]}"
    raise ConfigError(msg)


def transcribe(vocals: Path, output: Path, genre: str, device: str) -> dict[str, Any]:
    """qwen3-asr transcription; genre hint comes from insights.json or --genre."""
    import torch  # ty: ignore[import-not-found] # pyrefly: ignore[missing-import]
    from src.lyrics import LyricsExtract

    log.info(
        "qwen3-asr transcribing (genre='%s'); first run downloads %s (~GBs)...",
        genre,
        LyricsExtract.REPO_ASR,
    )
    extractor = LyricsExtract(device=torch.device(device), dtype=torch.float32)
    result = extractor(str(vocals), genre=genre)
    extractor.save(str(output), result)
    log.info('lyrics saved: file="%s"', output)
    return result


def align(vocals: Path, lyrics: Path, output: Path, device: str) -> Path:
    """Optional LyricsAlign pass producing word-level timestamps."""
    import torch  # ty: ignore[import-not-found] # pyrefly: ignore[missing-import]
    from src.align import LyricsAlign

    aligner = LyricsAlign(device=torch.device(device), dtype=torch.float32)
    result = aligner(str(vocals), str(lyrics))
    aligner.save(str(output), result)
    log.info('aligned lyrics saved: file="%s"', output)
    return output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials asr", description="Extract vocals and lyrics")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--genre", default="", help="override genre hint for ASR")
    parser.add_argument("--align", action="store_true", help="also force-align word timestamps")
    parser.add_argument("--device", default="", help="torch device override (cuda/cpu)")
    parser.add_argument("--compile", action="store_true", help="torch.compile demucs (slow start)")
    parser.add_argument("--force", action="store_true")
    return parser


def run_asr(args: argparse.Namespace) -> int:
    root = Path(args.project_root)
    cfg = load_season_config(root, args.account, config.validate_season(args.season))
    dirs = season_dirs(root, args.account, cfg.season)
    song = dirs["audio"] / cfg.song_file
    if not song.is_file():
        msg = f"source song not found: {song} (run init + analyze first)"
        raise ConfigError(msg)
    ffmpeg_tools.ensure_available()

    device = detect_device(args.device)
    log.info("asr device: %s", device)

    try:
        import src  # noqa: F401  (fail fast with a friendly message, not a traceback)
    except ImportError as exc:
        msg = f"asr deps missing ({exc}); install with: uv sync --extra asr"
        raise ConfigError(msg) from exc

    stem = Path(cfg.song_file).stem
    vocals = dirs["asr"] / f"{stem}-vocals.wav"
    lyrics = dirs["asr"] / f"{stem}-lyrics.json"
    aligned = dirs["asr"] / f"{stem}-lyrics-aligned.json"
    dirs["asr"].mkdir(parents=True, exist_ok=True)

    if not lyrics.is_file() or args.force:
        started = time.monotonic()
        separate_vocals(song, vocals, device, args.compile)
        timing.mark("demucs", time.monotonic() - started)
        genre = args.genre or load_insight_genre(dirs["analysis"])
        started = time.monotonic()
        transcribe(vocals, lyrics, genre, device)
        timing.mark("asr", time.monotonic() - started)
    else:
        log.info('skip asr (lyrics exist): file="%s"', lyrics)

    if args.align and (not aligned.is_file() or args.force):
        started = time.monotonic()
        align(vocals, lyrics, aligned, device)
        timing.mark("align", time.monotonic() - started)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_asr(args)
    except (ConfigError, ffmpeg_tools.FfmpegError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
