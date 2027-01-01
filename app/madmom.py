"""Workflow 2b - beat/downbeat analysis via the madmom submodule.

Runs deterministic signal analysis on the season source song and writes
`<season>/audio/analysis/madmom.json`: beat grid with bar positions,
downbeats, measured BPM/time signature, per-beat energy, the track drop, and
onsets. Downstream `analyze` (episode cuts) and `prompts` consume it when the
sha matches; everything stays optional - callers fall back to scene-cut
snapping / LLM guessing when the artifact is missing.

Idempotent like the other workflows: reuse the artifact when the recorded song
sha matches the current song, `--force` redoes it. The submodule import and
its Cython extensions are checked up front
(`cd madmom && ./build_cython.sh`).

Run: `python -m app.madmom` or `socials madmom`.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from app import config, progress
from app.config import ConfigError, load_season_config, season_dirs
from app.logger import log

MADMOM_PATH = "madmom.json"  # artifact name inside <season>/audio/analysis
# sidecar recording which song the analysis describes (shared with app.analyze)
SONG_SHA_NAME = "song.sha256"


def song_sha(path: Path) -> str:
    """sha256 of the song file bytes (artifact staleness key)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MadmomError(Exception):
    """Raised when the madmom submodule is unavailable or analysis fails."""


def _adopt_aiventra_log() -> None:
    """Point the submodule loggers' shared 'aiventra' logger at app logging.

    Two copies of the same bootstrap logger module ship in the workspace
    (madmom/logger.py as top-level 'logger', imported by src.analysis; and
    client/srv/logger.py, imported by cli). Both register the logging name
    'aiventra' and each self-installs a console RichHandler at import time.
    Under `serve`, the access-log wiring copies the socials handlers onto the
    root logger, and 'aiventra' still propagates - so every analysis line
    rendered twice (its own console handler + root's copy).

    Importing both modules here forces their one-shot import-time inits to
    run at this controlled point (before any later module re-imports hit the
    sys.modules cache). The 'aiventra' logger then takes the app's handler
    list - the SAME list object, so per-run file handlers attached during a
    run apply to it too - and stops propagating: each record emits exactly
    once, in app format, with the run's thread tag.
    """
    import importlib

    for module in ("logger", "srv.logger"):
        # the other submodule (client|madmom) may not be installed
        with contextlib.suppress(ImportError):
            importlib.import_module(module)
    sub_log = logging.getLogger("aiventra")
    sub_log.handlers = log.handlers  # type: ignore[assignment] # pyrefly: ignore
    sub_log.propagate = False


def _import_analysis() -> Any:
    """Import the submodule's src.analysis; fail clearly when it's not built."""
    try:
        from src import analysis  # pyrefly: ignore
    except ImportError as exc:
        msg = (
            "madmom analysis unavailable: "
            f"{exc} (initialize the submodule and build its extensions: "
            "'git submodule update --init madmom && cd madmom && "
            "uv pip install cython numpy setuptools wheel && ./build_cython.sh')"
        )
        raise MadmomError(msg) from exc
    _adopt_aiventra_log()
    return analysis


def _as_float_list(values: Any) -> list[float]:
    # tolerate None: the comprehensive analysis omits keys the madmom-only
    # fallback path would provide (e.g. missing beat positions)
    return [float(v) for v in values or () if isinstance(v, (int, float))]


def _as_int_list(values: Any) -> list[int]:
    """Numeric-only int cast: bool and stringified/None junk are dropped.

    Same reason `_as_float_list` filters: a foreign or hand-edited result must
    not crash the cast before validate_madmom_result ever runs.
    """
    return [int(v) for v in values or () if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _as_number(value: Any, fallback: float) -> float:
    """*value* as a float when it is numeric, else *fallback*."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return float(value)


def validate_madmom_result(data: Any) -> dict[str, Any]:
    """Validate the artifact shape before it is written / consumed downstream."""
    if not isinstance(data, dict):
        msg = "madmom result must be a JSON object"
        raise ValueError(msg)
    for key in ("bpm", "beats_per_bar", "bar_length_sec", "beats", "downbeats"):
        if key not in data:
            msg = f"madmom result missing '{key}'"
            raise ValueError(msg)
    if not isinstance(data["bpm"], (int, float)) or not 20 <= float(data["bpm"]) <= 300:
        msg = f"madmom bpm {data['bpm']!r} outside plausible 20..300"
        raise ValueError(msg)
    beats_per_bar = data["beats_per_bar"]
    # exclude bool: isinstance(True, int) is True but 1/12 bars would be nonsense
    if isinstance(beats_per_bar, bool) or not isinstance(beats_per_bar, int):
        msg = f"madmom beats_per_bar {beats_per_bar!r} must be an int"
        raise ValueError(msg)
    if not 1 <= beats_per_bar <= 12:
        msg = f"madmom beats_per_bar {beats_per_bar!r} outside 1..12"
        raise ValueError(msg)

    # every element must be numeric: a hand-edited or foreign artifact with
    # stringified values passed the old filter-based check but crashed
    # float() downstream (downbeats always had the all-elements check)
    def _all_numeric(seq: Any) -> bool:
        return all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in seq)

    if not isinstance(data["beats"], list) or not data["beats"] or not _all_numeric(data["beats"]):
        msg = "madmom beats must be a non-empty numeric array"
        raise ValueError(msg)
    if not isinstance(data["downbeats"], list) or not _all_numeric(data["downbeats"]):
        msg = "madmom downbeats must be a numeric array"
        raise ValueError(msg)
    bar_length = data["bar_length_sec"]
    if isinstance(bar_length, (int, float)) and float(bar_length) > 0:
        pass
    else:
        msg = f"madmom bar_length_sec {bar_length!r} must be > 0"
        raise ValueError(msg)
    return data


def run_analysis(song: Path) -> dict[str, Any]:
    """Run the full deterministic analysis on *song* and return the artifact dict."""
    analysis = _import_analysis()
    audio, sample_rate = analysis.load_audio(str(song))
    t0 = time.time()
    result: dict[str, Any] = analysis.run_comprehensive_analysis(audio, sample_rate=sample_rate)
    beat_grid = result.get("beat_grid") or {}
    meta = result.get("metadata") or {}
    energy = result.get("energy") or {}
    momentary = (energy.get("energy_momentary") or {}) if isinstance(energy, dict) else {}
    drop_time: float | None = None
    drop_strength: float | None = None
    try:
        drop, strength = analysis.detect_drop_rms_flux(audio, sample_rate=sample_rate)
        drop_time, drop_strength = round(float(drop), 3), round(float(strength), 3)
    except (ValueError, TypeError) as exc:
        # drop detection is best-effort; the rest of the artifact stays useful
        log.warning("drop detection failed: %s", exc)
    # metadata carries the summary numbers; beat_grid carries the grids. Guard
    # against a completely empty analysis before building the artifact.
    if not isinstance(meta.get("bpm"), (int, float)) or not beat_grid.get("all_beats"):
        msg = "madmom produced no beat grid (unusable analysis)"
        raise MadmomError(msg)
    artifact: dict[str, Any] = {
        "version": config.CONFIG_VERSION,
        "song": song.name,
        # the artifact carries its own staleness key: the shared song.sha256
        # sidecar is also written by app.analyze for its own insights.json, so
        # a song swap would otherwise re-certify THIS artifact for the wrong
        # song and merge its beat grid into the new one
        "song_sha256": song_sha(song),
        "bpm": round(float(meta["bpm"]), 1),
        "time_signature": str(meta.get("time_signature") or "unknown"),
        "beats_per_bar": int(_as_number(beat_grid.get("beats_per_bar"), 4.0)),
        "bar_length_sec": round(_as_number(beat_grid.get("bar_length_sec"), 60.0 / float(meta["bpm"])), 3),
        "beats": _as_float_list(beat_grid.get("all_beats")),
        "beat_positions": _as_int_list(beat_grid.get("all_beat_positions")),
        "downbeats": _as_float_list(beat_grid.get("downbeats")),
        "energy_momentary": {
            "times": _as_float_list(momentary.get("times")),
            "values": _as_float_list(momentary.get("values")),
        },
        "energy_per_beat": _as_float_list(energy.get("energy_per_beat") or []),
        "drop_time_sec": drop_time,
        "drop_strength": drop_strength,
        "elapsed": round(time.time() - t0, 2),
    }
    return validate_madmom_result(artifact)


def _recorded_sha(path: Path, data: dict[str, Any]) -> str:
    """The song sha this artifact claims to describe.

    The artifact's own `song_sha256` wins; the sidecar is the fallback for
    artifacts written before it existed.
    """
    recorded = data.get("song_sha256")
    if isinstance(recorded, str) and recorded.strip():
        return recorded.strip()
    sha_path = path.parent / SONG_SHA_NAME
    try:
        return sha_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def artifact_is_fresh(path: Path, song: Path, force: bool) -> bool:
    """True only when madmom.json exists, validates, and the song sha matches."""
    if force or not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return False
    try:
        validate_madmom_result(data)
    except ValueError:
        return False
    recorded = _recorded_sha(path, data)
    if not recorded:
        return False
    try:
        return recorded == song_sha(song)
    except OSError:
        return False


def load_artifact(path: Path) -> dict[str, Any] | None:
    """Best-effort consumer helper: artifact dict or None (fallback signal)."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return validate_madmom_result(data)
    except (ValueError, OSError):
        return None


def load_fresh_artifact(path: Path, song: Path) -> dict[str, Any] | None:
    """Consumer helper: artifact dict, or None when missing/corrupt/STALE.

    Unlike `load_artifact` this only trusts the artifact when the recorded
    song sha matches *song*, so a season pointing at a different song never
    silently merges telemetry from the previous one.
    """
    if not path.is_file() or not song.is_file():
        return None
    data = load_artifact(path)
    if data is None or not _recorded_sha(path, data):
        return None
    try:
        if song_sha(song) != _recorded_sha(path, data):
            log.info('madmom artifact stale for "%s" (song sha differs); ignoring', path.name)
            return None
    except OSError:
        return None
    return data


def madmom(root: Path, account: str, season: str, force: bool) -> int:
    cfg = load_season_config(root, account, season)
    dirs = season_dirs(root, account, season)
    song = dirs["audio"] / cfg.song_file
    if not song.is_file():
        raise ConfigError(f"source song not found: {song}")
    path = dirs["analysis"] / MADMOM_PATH
    sha = song_sha(song)
    progress.begin(1, "madmom")
    if artifact_is_fresh(path, song, force):
        log.info('reusing madmom artifact="%s" (song sha matches)', MADMOM_PATH)
        progress.report(1, 1, "cached")
        return config.EXIT_REUSED
    log.info("madmom: song=%s duration-probe skipped (submodule resamples)", song.name)
    log.info("madmom: analyzing (rnn+dbn beat tracking is the slow path)")
    artifact = run_analysis(song)
    config.save_json(path, artifact)
    (dirs["analysis"] / SONG_SHA_NAME).write_text(sha + "\n", encoding="utf-8")
    progress.report(1, 1, "beat analysis")
    log.info(
        "madmom: bpm=%s time_signature=%s beats_per_bar=%s beats=%d downbeats=%d drop=%s",
        artifact["bpm"],
        artifact["time_signature"],
        artifact["beats_per_bar"],
        len(artifact["beats"]),
        len(artifact["downbeats"]),
        artifact["drop_time_sec"],
    )
    log.info('madmom: saved file="%s" elapsed=%.1fs', path, artifact["elapsed"])
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="socials madmom", description="Beat/downbeat analysis")
    parser.add_argument("--project-root", default=config.DEFAULT_PROJECT_ROOT)
    parser.add_argument("--account", required=True)
    parser.add_argument("--season", required=True)
    parser.add_argument("--force", action="store_true", help="redo the analysis")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return madmom(Path(args.project_root), args.account, config.validate_season(args.season), args.force)
    except (ConfigError, MadmomError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
