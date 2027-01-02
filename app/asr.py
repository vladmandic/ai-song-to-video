"""Workflow 3 - audio ASR (docs/PLAN-2.md phase B).

demucs separates vocals to a downsampled 16 kHz mono audio, qwen3-asr transcribes
with the genre best-guessed in PLAN-1, optional forced alignment. Idempotent.
Run: `python -m app.asr` or `socials asr`. The asr stack (lyrics[asr]) is a
required dependency; it is imported directly, never shelled out. All heavy
imports (torch/demucs/qwen) stay inside function bodies so other workflows and
the server never load torch unless an asr step actually runs.
"""

from __future__ import annotations

import argparse
import json
import struct
import time
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from app import config, progress, timing
from app import cuda as cuda_tools
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log
from app.madmom import SONG_SHA_NAME, song_sha

if TYPE_CHECKING:
    import torch  # pyrefly: ignore[missing-import]

VOCALS_SR = 16000  # 16 kHz mono: small and lossless enough for ASR (PLAN-2 decision)
STEM_FORMAT = "mp3"  # separated stems are written as mp3, not wav


def detect_device(requested: str = "") -> str:
    """Resolve torch device: explicit --device wins, else cuda if available."""
    if requested:
        return requested
    import torch  # pyrefly: ignore[missing-import]

    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def load_insight_genre(analysis_dir: Path) -> str:
    """Best-guess genre from insights.json; 'auto' when absent or unset."""
    path = analysis_dir / "insights.json"
    if not path.is_file():
        log.info("Asr: no insights.json in dir='%s'; using genre='auto'", analysis_dir)
        return "auto"
    try:
        insights = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        # a corrupt/unreadable insights file must not abort the ASR workflow
        log.warning("Asr: file='%s' invalid JSON error='%s'; using genre='auto'", path.name, exc)
        return "auto"
    if not isinstance(insights, dict):
        log.warning("Asr: file='%s' not a JSON object; using genre='auto'", path.name)
        return "auto"
    genre = str(insights.get("genre", "") or "auto")
    return genre


STEM_TYPES = ("vocals", "drums", "bass", "other")


def stem_path(out_dir: Path, stem_name: str, stem: str) -> Path:
    """Conventional path for one separated stem: `<song stem>-<type>.mp3`."""
    return out_dir / f"{stem_name}-{stem}.mp3"


def missing_stems(out_dir: Path, stem_name: str) -> list[str]:
    """STEM_TYPES stems that do not exist yet for the given song stem."""
    return [stem for stem in STEM_TYPES if not stem_path(out_dir, stem_name, stem).is_file()]


def stems_fresh(out_dir: Path, song: Path) -> bool:
    """True when the cached stems/lyrics were produced from THIS song file.

    The stems are cached as plain files, so re-initializing a season with a
    different song under the same name would otherwise silently transcribe the
    OLD song's vocals; the song.sha256 sidecar (same convention as the
    madmom/analyze artifacts) detects that.
    """
    sidecar = out_dir / SONG_SHA_NAME
    if not sidecar.is_file():
        return False
    try:
        recorded = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return recorded == song_sha(song)


def separate_stems(
    song: Path,
    out_dir: Path,
    stem_name: str,
    device: str,
    redo: bool = False,
) -> dict[str, Path]:
    """demucs -> one 16 kHz mono stem per type; cached per stem.

    A single demucs forward pass already produces every stem (vocals/drums/
    bass/other); they are all saved next to the vocals stem as
    `<song stem>-<type>.mp3`. Stems that already exist are skipped, so a later
    run only separates when something is missing - unless *redo* is set
    (swapped song: the stale stems must not be certified against the new one).
    Never torch.compiled: this runs once per season, and the compile costs a
    cold start the workflow never gets back. Returns {stem: path} with a
    guaranteed 'vocals' entry (transcription depends on it).
    """
    import torch  # pyrefly: ignore[missing-import]
    from src.split import Demucs

    out_dir.mkdir(parents=True, exist_ok=True)
    todo = list(STEM_TYPES) if redo else missing_stems(out_dir, stem_name)
    if not todo:
        log.info("Asr: skipping stem separation all stems exist dir='%s'", out_dir)
        return {stem: stem_path(out_dir, stem_name, stem) for stem in STEM_TYPES}
    log.info(
        "Asr: demucs separating stems='%s' device='%s'",
        ", ".join(todo),
        device,
    )
    splitter = Demucs(
        _device=torch.device(device),
        _sr=VOCALS_SR,
        _mono=True,
        _compile=False,
    )
    result = splitter(str(song))  # library expects a path string, not Path
    saved: dict[str, Path] = {stem: stem_path(out_dir, stem_name, stem) for stem in STEM_TYPES if stem not in todo}
    for stem in result:
        name = str(stem["type"])
        if name not in STEM_TYPES or name not in todo:
            continue
        waveform = cast("torch.Tensor", stem["waveform"])  # dict values are object-typed
        sr = VOCALS_SR  # demucs resamples to target_sr; keep the known value typed
        target = stem_path(out_dir, stem_name, name)
        splitter.save(str(target), waveform, sr, mode=STEM_FORMAT)
        saved[name] = target
        log.info("Asr: stem saved file='%s' sample_rate=%d", target, sr)
    if not saved.get("vocals", Path()).is_file():
        msg = f"demucs produced no vocals stem; got {[s['type'] for s in result]}"
        raise ConfigError(msg)
    return saved


STEM_WAVEFORM_COLORS = {
    "vocals": "00e5ff",
    "drums": "ffb300",
    "bass": "ff4d6d",
    "other": "9e9e9e",
}


def write_png_text(path: Path, key: str, value: str) -> None:
    """Append a tEXt chunk before IEND (re-serializes; pngs are small single frames)."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    text = chunk(b"tEXt", key.encode("latin-1") + b"\x00" + value.encode("latin-1"))
    iend = data.rfind(b"IEND")
    if iend < 0:
        return
    path.write_bytes(data[: iend - 4] + text + data[iend - 4 :])


def read_png_text(path: Path, key: str) -> str:
    """Value of the first matching tEXt chunk, or "" (pure stdlib PNG header walk)."""
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ""
    pos = 8
    while pos + 8 <= len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        chunk_type = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if chunk_type == b"tEXt":
            name, _, value = body.partition(b"\x00")
            if name.decode("latin-1") == key:
                return value.decode("latin-1")
        elif chunk_type == b"IEND":
            break
        pos += 12 + length
    return ""


def stem_waveform_png(stem_wav: Path, out_png: Path, color: str = "00e5ff") -> Path:
    """Single-trace waveform image for one separated stem (mono source).

    showwavespic stretches the peak amplitude to fill the whole frame, so a
    fixed-size box leaves big empty margins around quiet stems. We render
    tall, measure the actual content band from the rendered png (alpha),
    then crop to that band plus a small symmetric pad.
    """
    ffmpeg_tools.ensure_available()
    import numpy as np
    from PIL import Image  # dependency of the lyrics[asr] stack; used only here

    width, tall = 1280, 640
    pad = 16
    filterchain = f"showwavespic=s={width}x{tall}:colors={color}"
    # render tall, then measure where the trace actually is
    tmp_png = out_png.with_name(f"{out_png.stem}-tmp.png")
    ffmpeg_tools.run(
        [
            "ffmpeg",
            *ffmpeg_tools.BASE_FLAGS,
            "-y",
            "-i",
            str(stem_wav),
            "-lavfi",
            filterchain,
            str(tmp_png),
        ],
        summary=f'stem waveform render -> image="{out_png.name}"',
    )
    y0, y1 = 0, tall
    try:
        alpha = np.array(Image.open(tmp_png).getchannel("A"))
        rows = np.where(alpha.max(axis=1) > 0)[0]
        if rows.size > 0:
            y0 = max(0, int(rows.min()) - pad)
            y1 = min(tall, int(rows.max()) + 1 + pad)
    finally:
        tmp_png.unlink(missing_ok=True)
    ffmpeg_tools.run(
        [
            "ffmpeg",
            *ffmpeg_tools.BASE_FLAGS,
            "-y",
            "-i",
            str(stem_wav),
            "-lavfi",
            f"{filterchain},crop={width}:{y1 - y0}:0:{y0}",
            str(out_png),
        ],
        summary=f'stem waveform image -> image="{out_png.name}"',
    )
    write_png_text(out_png, "socials-stem-wave", "v6")
    return out_png


def ensure_stem_waveforms(out_dir: Path, stem_name: str, stems: dict[str, Path]) -> None:
    """Render `<song stem>-<type>-wave.png` for every separated stem.

    Idempotent: a wave png is re-rendered only when missing or tagged with an
    older render scheme. The images make each stem inspectable in the
    artifacts viewer next to the wavs they describe.
    """
    for name, wav in stems.items():
        png = out_dir / f"{stem_name}-{name}-wave.png"
        if not wav.is_file():
            continue
        # skip only when the png carries the CURRENT render tag and is newer
        # than the stem it depicts (re-separated stems must re-render)
        if png.is_file() and png.stat().st_mtime >= wav.stat().st_mtime and read_png_text(png, "socials-stem-wave") == "v6":
            continue
        try:
            stem_waveform_png(wav, png, STEM_WAVEFORM_COLORS.get(name, "00e5ff"))
        except ffmpeg_tools.FfmpegError as exc:
            log.warning("Asr: stem waveform failed stem='%s' error='%s'", name, exc)


def transcribe(vocals: Path, output: Path, genre: str, device: str) -> dict[str, Any]:
    """qwen3-asr transcription; genre hint comes from insights.json or --genre."""
    import torch  # pyrefly: ignore[missing-import]
    from src.lyrics import LyricsExtract

    log.info(
        "Asr: qwen3-asr transcribing genre='%s' model='%s'",
        genre,
        LyricsExtract.REPO_ASR,
    )
    extractor = LyricsExtract(device=torch.device(device), dtype=torch.float32)
    result = extractor(str(vocals), genre=genre)
    extractor.save(str(output), result)
    log.info("Asr: lyrics saved file='%s'", output)
    return result


def align(vocals: Path, lyrics: Path, output: Path, device: str) -> Path:
    """Optional LyricsAlign pass producing word-level timestamps."""
    import torch  # pyrefly: ignore[missing-import]
    from src.align import LyricsAlign

    aligner = LyricsAlign(device=torch.device(device), dtype=torch.float32)
    result = aligner(str(vocals), str(lyrics))
    aligner.save(str(output), result)
    log.info("Asr: aligned lyrics saved file='%s'", output)
    return output


def release_local_llm(root: Path, step: str) -> None:
    """Hand the local LLM's GPU memory back before a GPU-heavy workflow step.

    demucs/qwen and the LLM server share one GPU (docs/PLAN-10.md), so a local
    endpoint's weights are released right before the step. Best effort: an
    unreadable project config or a remote endpoint just means the step runs
    with whatever memory happens to be free.
    """
    try:
        project_cfg = config.load_project_config(root)
    except (ConfigError, OSError, ValueError) as exc:
        log.warning("Asr: project config unreadable error='%s'; skipping the llm unload", exc)
        return
    llm_tools.unload_if_local(project_cfg.llm, step)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials asr", description="Extract vocals and lyrics")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--genre", default="", help="override genre hint for ASR")
    parser.add_argument("--align", action="store_true", help="also force-align word timestamps")
    parser.add_argument("--device", default="", help="torch device override (cuda/cpu)")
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

    # the toolkit has to be resolvable BEFORE torch/cuDNN JIT anything: an
    # unresolvable ptxas surfaces as a bare "Cannot find ptxas" mid-inference
    cuda_tools.prepare("asr")
    device = detect_device(args.device)
    log.info("Asr: device='%s'", device)

    try:
        # fail fast with a friendly message, not a traceback
        import src  # noqa: F401  # pylint: disable=unused-import
    except ImportError as exc:
        msg = f"asr deps missing ({exc}); install with: uv sync --extra asr"
        raise ConfigError(msg) from exc

    # one transcription per season: nothing here is worth compiling
    cuda_tools.force_eager()

    stem = Path(cfg.song_file).stem
    lyrics = dirs["asr"] / f"{stem}-lyrics.json"
    aligned = dirs["asr"] / f"{stem}-lyrics-aligned.json"
    dirs["asr"].mkdir(parents=True, exist_ok=True)
    stems: dict[str, Path] = {}

    # three possible actions: stem separation, transcription, alignment; the
    # alignment step only exists when --align was asked for
    steps = 2 + (1 if args.align else 0)
    done = 0
    did_work = False  # any generated artifact; an all-reused pass exits EXIT_REUSED
    progress.begin(steps, "asr")

    # a swapped-in song (re-init under the same song_file name) invalidates the
    # cached stems + transcripts even when the lyrics file still exists
    fresh = stems_fresh(dirs["asr"], song)
    # only spend an LLM unload when this run really puts the GPU to work: a
    # fully cached pass must not force the next step to reload the weights
    will_work = args.force or not fresh or not lyrics.is_file() or (args.align and not aligned.is_file())
    if will_work:
        release_local_llm(root, "the asr step")
    if not lyrics.is_file() or args.force or not fresh:
        if lyrics.is_file() and not fresh:
            log.info("Asr: song changed since the cached asr run; re-running")
        did_work = True
        # a swapped song must re-separate even when every stem name still
        # exists: otherwise the OLD song's stems would be transcribed and
        # then certified against the new song's sha - a stale transcript
        redo = args.force or not fresh
        started = time.monotonic()
        stems = separate_stems(song, dirs["asr"], stem, device, redo=redo)
        timing.mark("demucs", time.monotonic() - started)
        done += 1
        progress.report(done, steps, "stems")
        vocals = stems["vocals"]
        ensure_stem_waveforms(dirs["asr"], stem, stems)
        genre = args.genre or load_insight_genre(dirs["analysis"])
        started = time.monotonic()
        transcribe(vocals, lyrics, genre, device)
        timing.mark("asr", time.monotonic() - started)
        done += 1
        progress.report(done, steps, "lyrics")
        (dirs["asr"] / SONG_SHA_NAME).write_text(song_sha(song) + "\n", encoding="utf-8")
    else:
        log.info("Asr: skipping asr lyrics exist file='%s'", lyrics)
        done += 2
        progress.report(done, steps, "asr cached")
        vocals = stems["vocals"] if stems else stem_path(dirs["asr"], stem, "vocals")
        # stems may already exist from an earlier run; keep their waveforms current
        existing = {name: stem_path(dirs["asr"], stem, name) for name in STEM_TYPES}
        ensure_stem_waveforms(dirs["asr"], stem, existing)

    if args.align and (not aligned.is_file() or args.force or not fresh):
        started = time.monotonic()
        align(vocals, lyrics, aligned, device)
        timing.mark("align", time.monotonic() - started)
        did_work = True
        progress.report(steps, steps, "alignment")
    elif args.align:
        progress.report(steps, steps, "alignment cached")
    return config.EXIT_REUSED if not did_work else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_asr(args)
    except (ConfigError, ffmpeg_tools.FfmpegError) as exc:
        log.error("Asr: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
