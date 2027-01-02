"""DLSS workflow - enhance the provider renders before finalize (docs/PLAN-7.md).

The video workflow (app/video.py) leaves the raw provider renders in
video/raw/; this workflow runs the dlss pipeline over them (NeuralRender
denoise/sharpen, FrameGen interpolation, SuperRes upscaling - chosen by the
season config `dlss_ops` string) BEFORE the finalize 7b re-mux, because the
dlss output carries no audio track. The provider original is preserved as
`<name>.provider.mp4` and every run enhances from that backup, so changing
the options re-processes the provider render instead of double-enhancing.
A `<name>.dlss.json` sidecar records the options + provider/output sha256
so unchanged episodes are skipped (a provider re-render that replaced the
raw file is detected and becomes the new backup); --force redoes them. Run:
`python -m app.dlss` or `socials dlss`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from app import config, progress
from app import ffmpeg as ffmpeg_tools
from app import llm as llm_tools
from app import video as video_tools
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log

# sidecar/backup naming next to the raw render: <season>-<ep>.provider.mp4
# holds the untouched provider output, <season>-<ep>.dlss.json the freshness
# record for the enhanced <season>-<ep>.mp4 in the same directory.
PROVIDER_SUFFIX = ".provider.mp4"
SIDECAR_SUFFIX = ".dlss.json"
TMP_SUFFIX = ".dlss-tmp.mp4"
# the sidecar app.watermark writes next to the raw render (mirrors that
# module's SIDECAR_SUFFIX; a top-level import would be circular here): it
# explains why a watermarked raw differs from this module's record
WATERMARK_SIDECAR_SUFFIX = ".watermark.json"


def file_sha256(path: Path) -> str:
    """sha256 of a file's bytes (sidecar staleness key)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dlss_options(cfg: Any) -> dict[str, Any]:
    """The dlss knobs as the pipeline expects them.

    The operation/scale/factor knobs come from the season config; the
    encoder + rate follow the project codecs settings (software encoder of
    the configured family - see app/ffmpeg.dlss_encode) and are part of the
    record so changing the settings re-enhances.
    """
    encoder, rate = ffmpeg_tools.dlss_encode()
    options: dict[str, Any] = {
        "ops": cfg.dlss_ops,
        "vsr_scale": float(cfg.dlss_vsr_scale),
        "fg_factor": int(cfg.dlss_fg_factor),
        "encoder": encoder,
        "crf": rate,
        "pix_fmt": ffmpeg_tools.pix_fmt_for(encoder),
        "preset": ffmpeg_tools.dlss_preset(),
    }
    # NR knobs: always explicit numbers (the CLI flags stay passed so a
    # knob change re-enhances instead of mixing with profile state)
    for attr, key in (
        ("dlss_nr_intensity", "nr_intensity"),
        ("dlss_nr_colour", "nr_colour"),
        ("dlss_nr_local_tone", "nr_local_tone"),
        ("dlss_nr_skin_structure", "nr_skin_structure"),
    ):
        value = getattr(cfg, attr)
        options[key] = 1.0 if value is None else float(value)  # legacy null
    return options


def resolve_device(device: str) -> str:
    """Empty device setting = auto-detect (cuda when available, else cpu)."""
    if device:
        return device
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def _read_sidecar(sidecar: Path) -> dict[str, Any]:
    """The sidecar record, or {} when missing/corrupt."""
    if not sidecar.is_file():
        return {}
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def episode_enhanced(dirs: dict[str, Path], options: dict[str, Any], file: str) -> bool:
    """True when a delivered episode's raw render carries a fresh sidecar.

    Drives the UI pipeline dot and the season status `dlss_exists` flag: the
    enhanced render must exist and its sha must match the sidecar record
    carrying the current options (a swapped render or changed options
    report as not enhanced).
    """
    if not file:
        return False
    raw = dirs[video_tools.RAW_DIR] / file
    if not raw.is_file():
        return False
    data = _read_sidecar(dirs[video_tools.RAW_DIR] / (file + SIDECAR_SUFFIX))
    if data.get("options") != options:
        return False
    try:
        return file_sha256(raw) == data.get("output_sha256")
    except OSError:
        return False


def _run_pipeline(
    src: Path,
    dst: Path,
    options: dict[str, Any],
    device: str,
) -> None:
    """Invoke the dlss module over one file through its own argparse surface.

    The dlss CLI reads sys.argv, so the arguments are passed by swapping the
    argv list for the duration of parse_args(); everything the workflow does
    not set keeps the dlss module defaults.
    """
    import dlss as dlss_mod

    argv = [
        "dlss",
        "--input",
        str(src),
        "--output",
        str(dst),
        "--ops",
        options["ops"],
        "--device",
        device,
        "--codec",
        options["encoder"],
        "--crf",
        str(options["crf"]),
        "--pix-fmt",
        options["pix_fmt"],
        "--preset",
        options["preset"],
        "--vsr-scale",
        str(options["vsr_scale"]),
        "--fg-factor",
        str(options["fg_factor"]),
    ]
    # a None knob (legacy sidecars/tests) keeps the dlss module default
    for flag, key in (
        ("--nr-intensity", "nr_intensity"),
        ("--nr-colour", "nr_colour"),
        ("--nr-local-tone", "nr_local_tone"),
        ("--nr-skin-structure", "nr_skin_structure"),
    ):
        if options.get(key) is not None:
            argv += [flag, str(options[key])]
    saved = sys.argv
    sys.argv = argv
    try:
        args = dlss_mod.parse_args()
    finally:
        sys.argv = saved
    dlss_mod.dlss(args)


def dlss_episode(
    cfg: Any,
    dirs: dict[str, Path],
    episode: str,
    device: str,
    force: bool,
) -> bool:
    """Enhance one episode's raw render in place; True when it is enhanced now.

    Per-episode contract like the finalize workflow: a missing render is a
    logged skip, a pipeline failure raises and the caller records it.
    """
    name = video_tools.video_name(cfg, episode)
    raw = dirs[video_tools.RAW_DIR] / name
    provider = dirs[video_tools.RAW_DIR] / (name + PROVIDER_SUFFIX)
    sidecar = dirs[video_tools.RAW_DIR] / (name + SIDECAR_SUFFIX)
    options = dlss_options(cfg)
    if not raw.is_file():
        log.warning("Dlss: episode='%s' no raw render to enhance (run video first); skipping", episode)
        return False
    record = _read_sidecar(sidecar)
    raw_sha = file_sha256(raw)
    if not force and record.get("options") == options and raw_sha == record.get("output_sha256"):
        log.info("Dlss: episode='%s' already enhanced (skip)", episode)
        return True
    # a render that changed under a record was replaced by a provider
    # re-render: the new bytes are the provider original now
    replaced = bool(record) and raw_sha != record.get("output_sha256")
    if replaced:
        wm_record = _read_sidecar(dirs[video_tools.RAW_DIR] / (name + WATERMARK_SIDECAR_SUFFIX))
        if wm_record.get("output_sha256") == raw_sha:
            # the watermark module explains the difference: the raw is a marked
            # copy of the untouched .provider.mp4 backup. Replacing the backup
            # with the marked raw would bake the mark into the enhancement and
            # the later finalize re-burn would double-mark the result, so the
            # backup stays the source and the mark simply gets re-burned after.
            log.info("Dlss: episode='%s' raw carries the watermark; enhancing the untouched backup", episode)
            replaced = False
    if not provider.is_file():
        if record:
            log.warning(
                "Dlss: episode='%s' provider backup missing; using the current raw render as the source",
                episode,
            )
        shutil.copyfile(raw, provider)
    elif replaced:
        log.info("Dlss: episode='%s' raw render replaced; becomes the new provider original", episode)
        shutil.copyfile(raw, provider)
    provider_sha = file_sha256(provider)
    log.info("Dlss: episode='%s' enhancing file='%s' ops='%s' device='%s'", episode, name, options["ops"], device)
    tmp = dirs[video_tools.RAW_DIR] / (name + TMP_SUFFIX)
    # clear any stale tmp first (an interrupted run leaves one behind):
    # the raw render itself stays untouched until the replace below
    tmp.unlink(missing_ok=True)
    _run_pipeline(provider, tmp, options, device)
    tmp.replace(raw)
    config.save_json(
        sidecar,
        {
            "options": options,
            "provider_sha256": provider_sha,
            "output_sha256": file_sha256(raw),
            "device": device,
        },
    )
    return True


def dlss_workflow(
    root: Path,
    account: str,
    season: str,
    force: bool,
    episodes_filter: str,
) -> int:
    """Enhance every generated episode's raw render, then hand over to finalize."""
    cfg = load_season_config(root, account, config.validate_season(season))
    options = dlss_options(cfg)
    if not options["ops"]:
        log.info("Dlss: dlss_ops empty; step disabled, nothing to do")
        return config.EXIT_REUSED
    project_cfg = config.load_project_config(root)
    device = resolve_device(project_cfg.device)
    dirs = season_dirs(root, account, cfg.season)
    episodes_path = dirs["analysis"] / "episodes.json"
    if not episodes_path.is_file():
        msg = f"{episodes_path}: not found (run analyze first)"
        raise ConfigError(msg)
    episodes = json.loads(episodes_path.read_text(encoding="utf-8"))["episodes"]

    selected = video_tools.parse_episodes_filter(episodes_filter) if episodes_filter else []
    ids = [str(entry.get("id")) for entry in episodes]
    targets = selected or ids
    unknown = [ep for ep in targets if ep not in ids]
    if unknown:
        msg = f"episodes {', '.join(unknown)} not in episodes.json"
        raise ConfigError(msg)

    manifest = video_tools.load_manifest(dirs)
    todo: list[str] = []
    for episode in targets:
        entry = manifest.entries.get(episode)
        if entry is None or entry.status != "completed":
            log.warning("Dlss: episode='%s' not generated yet (run video first); skipping", episode)
            continue
        todo.append(episode)

    progress.begin(len(todo), "dlss")
    run_id = progress.current()
    failures = 0
    did_work = False  # any episode enhanced now; an all-fresh pass exits EXIT_REUSED
    if todo:
        # the dlss pipeline lives on this machine's GPU: a local LLM endpoint
        # shares that memory, so its weights are released before we start
        # (docs/PLAN-10.md). A fully-skip pass costs one HTTP call at most.
        llm_tools.unload_if_local(project_cfg.llm, "the dlss step")
    for done, episode in enumerate(todo, start=1):
        if run_id is not None and progress.cancelled(run_id):
            log.info("Dlss: run cancelled; stopping")
            return 0
        # a fresh sidecar certifies the raw render: short-circuit here so the
        # workflow can tell reuse apart from work (dlss_episode's own skip
        # branch stays for direct callers)
        if not force and episode_enhanced(dirs, options, video_tools.video_name(cfg, episode)):
            log.info("Dlss: episode='%s' already enhanced (skip)", episode)
            progress.report(done, len(todo), f"{episode} skipped")
            continue
        try:
            enhanced = dlss_episode(cfg, dirs, episode, device, force)
        # one bad episode must not abort the season: unexpected errors are
        # logged and counted like the per-episode failure paths
        # pylint: disable-next=broad-exception-caught
        except Exception as exc:
            log.error("Dlss: episode='%s' failed error='%s'", episode, exc, exc_info=True)
            failures += 1
            progress.report(done, len(todo), f"{episode} failed")
            continue
        # dlss_episode returns False for a missing raw render: the step reported
        # "enhanced" and exited 0 for a season where nothing could be enhanced
        progress.report(done, len(todo), f"{episode} {'enhanced' if enhanced else 'missing'}")
        if not enhanced:
            failures += 1
        else:
            did_work = True
    if failures:
        log.error("Dlss: failed episodes=%d/%d", failures, len(todo))
        return 1
    return config.EXIT_REUSED if not did_work else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="socials dlss",
        description="Enhance the raw provider renders before finalize (denoise/interp/upscale)",
    )
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--episodes", default="", help="comma-separated episode filter (e01,e03)")
    parser.add_argument("--force", action="store_true", help="redo enhanced entries")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return dlss_workflow(
            Path(args.project_root),
            args.account,
            args.season,
            bool(args.force),
            str(args.episodes),
        )
    except (ConfigError, ValueError) as exc:
        log.error("Dlss: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
