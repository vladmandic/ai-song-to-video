"""Watermark burn-in - first step of the finalize workflow.

When the season config carries `watermark_enabled`, the finalize workflow
burns the watermark image into each raw provider render before the 7b re-mux
(this module owns that step). The overlay is one ffmpeg pass (scale + overlay
filters); the provider original is preserved as `<name>.provider.mp4` - the
same backup the dlss step uses - and every run (re-)burns from that backup,
so changing the options or re-running never double-burns. A
`<name>.watermark.json` sidecar records the options + provider/output sha256
so unchanged episodes are skipped; a provider/dlss re-render that replaced the
raw file is detected (raw no longer matches the sidecar) and re-burns.

The burn source is never the watermarked raw itself: when a fresh dlss record
certifies the raw render as its enhanced output, THAT enhanced render is the
burn source (burning the provider original would silently discard the
enhancement); the exact source bytes are preserved as `<name>.premark.mp4` so
re-burns after an option change rebuild from it, never double-burn.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
from pathlib import Path
from typing import Any

from app import config
from app import dlss as dlss_tools
from app import ffmpeg as ffmpeg_tools
from app import video as video_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log

PROVIDER_SUFFIX = ".provider.mp4"  # shared with the dlss backup in video/raw/
SIDECAR_SUFFIX = ".watermark.json"
TMP_SUFFIX = ".watermark-tmp.mp4"
# the unwatermarked render a burn was made from: re-burns read it back so a
# changed-option re-burn never overlays a render that already carries the mark
PREMARK_SUFFIX = ".premark.mp4"
# the burn-in is an intermediate render: fixed near-lossless rate on the
# encoder the dlss intermediate uses (dlss_encode)
BURN_CRF = 16


def file_sha256(path: Path) -> str:
    """sha256 of a file's bytes (sidecar staleness key)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def watermark_options(cfg: Any) -> dict[str, Any]:
    """The watermark knobs as the burn-in expects them (sidecar record)."""
    return {
        "image": cfg.watermark_image,
        "position": cfg.watermark_position,
        "scale": float(cfg.watermark_scale),
        "opacity": float(cfg.watermark_opacity),
        "padding": float(cfg.watermark_padding),
    }


def _read_sidecar(sidecar: Path) -> dict[str, Any]:
    """The sidecar record, or {} when missing/corrupt."""
    if not sidecar.is_file():
        return {}
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def episode_watermarked(
    dirs: dict[str, Path],
    options: dict[str, Any],
    file: str,
) -> bool:
    """True when the raw render already carries exactly this watermark."""
    raw = dirs[video_tools.RAW_DIR] / file
    if not raw.is_file():
        return False
    data = _read_sidecar(dirs[video_tools.RAW_DIR] / (file + SIDECAR_SUFFIX))
    if data.get("options") != options:
        return False
    provider = dirs[video_tools.RAW_DIR] / (file + PROVIDER_SUFFIX)
    try:
        return file_sha256(raw) == data.get("output_sha256") and (not provider.is_file() or file_sha256(provider) == data.get("provider_sha256"))
    except OSError:
        return False


def _random_position(seed: str) -> tuple[int, int]:
    """Stable pseudo-random x/y keeping the overlay inside the frame.

    The reference's 'random' position picks a fresh spot per run; here the
    sidecar would mark the episode up-to-date while a re-run moved the
    watermark, so the placement is seeded from the file name instead.
    """
    rng = random.Random(seed)
    # both percentages feed (W-w)*pct/100 and (H-h)*pct/100: valid offsets
    # span 0..100 percent of the travel range, so anything above 100 would
    # push the mark off-screen (ffmpeg's overlay does not clamp)
    return (
        rng.randint(0, 100),  # percent of the frame-width travel range
        rng.randint(0, 100),  # percent of the frame-height travel range
    )


def burn_watermark(
    src: Path,
    dst: Path,
    image: Path,
    options: dict[str, Any],
    seed: str,
) -> None:
    """One ffmpeg pass: scale the watermark to the render and overlay it."""
    scale = float(options["scale"])
    pad = float(options.get("padding", 0.0))
    opacity = float(options.get("opacity", 1.0))
    pos = options["position"]
    if pos == "random":
        # the mark keeps its aspect and fits the frame width share; the spot
        # is a stable pseudo-random placement inside the frame
        x_pct, y_pct = _random_position(seed)
        width = f"min(iw,main_w*{scale})"
        x, y = f"(W-w)*{x_pct}/100", f"(H-h)*{y_pct}/100"
    else:
        # padding insets the mark from its anchored frame edge(s)
        width = f"iw*{scale}"
        side = pos.split("/")[1] if "/" in pos else "center"
        if side == "left":
            x = f"main_w*{pad}" if pad > 0 else "0"
        elif side == "right":
            x = f"W-w-main_w*{pad}" if pad > 0 else "W-w"
        else:
            x = "(W-w)/2"
        if pos == "center":
            y = "(H-h)/2"
        elif pos.startswith("top"):
            y = f"main_h*{pad}" if pad > 0 else "0"
        else:
            y = f"H-h-main_h*{pad}" if pad > 0 else "H-h"
    # the mark scales against the render frame via scale2ref: a plain `scale`
    # filter cannot evaluate the scale2ref variables (main_w is rejected with
    # EINVAL), so the random-position width expression only parses here.
    # scale2ref takes the mark as the first input and the render as the
    # reference, emitting the scaled mark (pad 0) and the untouched render
    # (pad 1); both must be consumed. The alpha step keeps the configured
    # opacity honest - the overlay chain otherwise burns an opaque mark - and
    # its alpha survives the scale2ref format conversion.
    alpha = ""
    if opacity < 1.0:
        alpha = f"[1:v]format=rgba,colorchannelmixer=aa={opacity}[wm0];"
    vf = f"{alpha}{'[wm0]' if alpha else '[1:v]'}[0:v]scale2ref=w='{width}':h=-2:flags=lanczos[wm][mv];[mv][wm]overlay={x}:{y}"
    encoder, _ = ffmpeg_tools.dlss_encode()
    ffmpeg_tools.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            str(src),
            "-i",
            str(image),
            "-filter_complex",
            vf,
            "-c:v",
            encoder,
            "-crf",
            str(BURN_CRF),
            # 10-bit families keep their depth: an 8-bit burn would downgrade
            # every delivery encoded from this intermediate
            "-pix_fmt",
            ffmpeg_tools.pix_fmt_for(encoder),
            "-an",
            str(dst),
        ],
        summary=f"watermark: burn-in {src.name}",
    )


def watermark_episode(
    cfg: Any,
    dirs: dict[str, Path],
    episode: str,
    force: bool,
) -> bool:
    """Burn the watermark into one episode's raw render.

    Returns True when the raw now carries the configured watermark (already
    up-to-date or freshly burned); False when the step is disabled, the image
    is missing, or the burn failed.
    """
    if not cfg.watermark_enabled or not cfg.watermark_image:
        return False
    name = video_tools.video_name(cfg, episode)
    raw = dirs[video_tools.RAW_DIR] / name
    if not raw.is_file():
        return False
    image = dirs["base"] / cfg.watermark_image
    if not image.is_file():
        log.warning("Watermark: episode='%s' watermark image missing file='%s'", episode, cfg.watermark_image)
        return False
    options = watermark_options(cfg)
    if not force and episode_watermarked(dirs, options, name):
        return True
    raw_sha = file_sha256(raw)
    record = _read_sidecar(dirs[video_tools.RAW_DIR] / (name + SIDECAR_SUFFIX))
    provider = dirs[video_tools.RAW_DIR] / (name + PROVIDER_SUFFIX)
    premark = dirs[video_tools.RAW_DIR] / (name + PREMARK_SUFFIX)
    if not provider.is_file():
        # keep an untouched copy of whatever the render was before this module
        # ever touched it; a dlss run has usually already made this backup.
        # when the raw itself already carries the mark and the premark backup
        # survives, the backup is the untouched source - copying the marked
        # raw would bake the current mark into the "original"
        if record and raw_sha == record.get("output_sha256") and premark.is_file():
            log.warning("Watermark: episode='%s' provider backup missing; restoring it from the premark", episode)
            shutil.copyfile(premark, provider)
        else:
            shutil.copyfile(raw, provider)
    dlss_record = _read_sidecar(dirs[video_tools.RAW_DIR] / (name + dlss_tools.SIDECAR_SUFFIX))
    # burn source: never the watermarked raw itself
    dlss_output = str(dlss_record.get("output_sha256") or "")
    recorded_output = str(record.get("output_sha256") or "")
    if dlss_output and dlss_output == raw_sha and raw_sha != file_sha256(provider):
        # a fresh dlss record certifies the raw render as its enhanced output:
        # the enhancement must survive the burn, so it is the source, and its
        # exact bytes go into the premark backup for later re-burns
        source = raw
        shutil.copyfile(raw, premark)
    elif recorded_output and raw_sha == recorded_output and premark.is_file():
        # the raw carries this watermark already: rebuild from the saved
        # unwatermarked source so options changes never double-burn
        source = premark
    elif record and raw_sha != recorded_output:
        # a provider re-render (or hand swap) replaced the raw under this
        # sidecar: the new bytes are the untouched original now, and the old
        # premark backup no longer describes it
        shutil.copyfile(raw, provider)
        premark.unlink(missing_ok=True)
        source = raw
    else:
        # the untouched provider original (also what a plain video render is)
        source = provider
    try:
        tmp = dirs[video_tools.RAW_DIR] / (name + TMP_SUFFIX)
        burn_watermark(source, tmp, image, options, seed=name)
        tmp.replace(raw)
        (dirs[video_tools.RAW_DIR] / (name + SIDECAR_SUFFIX)).write_text(
            json.dumps(
                {
                    "options": options,
                    "provider_sha256": file_sha256(provider),
                    "output_sha256": file_sha256(raw),
                    "source": source.name,
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
        log.info("Watermark: episode='%s' burned from='%s'", episode, source.name)
        return True
    except ffmpeg_tools.FfmpegError as exc:
        log.error("Watermark: episode='%s' burn failed error='%s'", episode, exc)
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="socials watermark",
        description="Burn the watermark into the season's raw renders (normally run as the first step of the finalize workflow)",
    )
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--episodes", default="", help="comma-separated episode filter (e01,e03)")
    parser.add_argument("--force", action="store_true", help="redo watermarked entries")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_season_config(Path(args.project_root), args.account, args.season)
    except ConfigError as exc:
        log.error("Watermark: %s", exc)
        return 1
    if not cfg.watermark_enabled:
        log.info("Watermark: disabled; nothing to do")
        return 0
    dirs = season_dirs(Path(args.project_root), args.account, args.season)
    # the project-level ffmpeg path + codec settings apply process-wide, exactly
    # like the finalize workflow does before it burns: without them a standalone
    # run uses PATH ffmpeg and the default codec, so the same season produces a
    # different intermediate than the finalize pass would
    try:
        project_cfg = config.load_project_config(Path(args.project_root))
    except (ConfigError, OSError, ValueError):
        project_cfg = None
    if project_cfg is not None:
        ffmpeg_tools.set_tool_path(project_cfg.ffmpeg_path)
        ffmpeg_tools.set_codecs(project_cfg.codecs)
    selected = video_tools.parse_episodes_filter(args.episodes)
    if not selected:
        # empty filter = every episode, like the other workflows: fall back to
        # the manifest entries (the watermark pass only does anything for
        # completed ones anyway)
        manifest = video_tools.load_manifest(dirs)
        selected = sorted(manifest.entries)
    done = 0
    for episode in selected:
        if watermark_episode(cfg, dirs, episode, args.force):
            done += 1
    log.info("Watermark: watermarked episodes=%d", done)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
