"""Unit tests for the dlss workflow (app/dlss.py, docs/PLAN-7.md).

The dlss pipeline itself needs torch + models; these tests exercise the
workflow state machine (provider backup, sidecar freshness, skip/redo
paths) against a fake `_run_pipeline` and the config validation rules.
"""

# fixtures shadow module names, signature-mirroring fakes ignore params, and
# the state-machine tests poke the module-private pipeline seam on purpose
# pylint: disable=redefined-outer-name,unused-argument,protected-access

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from app import config
from app import dlss as dlss_module
from app import ffmpeg as ffmpeg_tools
from app import video as video_tools


class Cfg:
    """Season config stand-in carrying only the dlss fields."""

    season = "s01"
    dlss_ops = "nsf"
    dlss_vsr_scale = 2.0
    dlss_fg_factor = 2
    dlss_nr_intensity = 1.0
    dlss_nr_colour = 1.0
    dlss_nr_local_tone = 1.0
    dlss_nr_skin_structure = 1.0


def make_dirs(tmp_path: Path) -> dict[str, Path]:
    dirs = {"raw": tmp_path / "raw", "video": tmp_path / "video", "analysis": tmp_path / "a"}
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return dirs


def raw_path(dirs: dict[str, Path], episode: str = "e01") -> Path:
    return dirs["raw"] / f"s01-{episode}.mp4"


def provider_path(dirs: dict[str, Path], episode: str = "e01") -> Path:
    return dirs["raw"] / f"s01-{episode}.mp4{dlss_module.PROVIDER_SUFFIX}"


def sidecar_path(dirs: dict[str, Path], episode: str = "e01") -> Path:
    return dirs["raw"] / f"s01-{episode}.mp4{dlss_module.SIDECAR_SUFFIX}"


class FakePipeline:
    """Records the calls and writes a deterministic fake output file."""

    def __init__(self) -> None:
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, src: Path, dst: Path, options: dict[str, Any], device: str) -> None:
        self.calls.append((src, dst))
        # the fake output differs from the input by one byte suffix
        dst.write_bytes(src.read_bytes() + b"-enhanced")


@pytest.fixture()
def fake_pipeline(monkeypatch: pytest.MonkeyPatch) -> FakePipeline:
    fake = FakePipeline()
    monkeypatch.setattr(dlss_module, "_run_pipeline", fake)
    return fake


class TestDlssOptions:
    def test_maps_season_fields(self):
        options = dlss_module.dlss_options(Cfg())
        assert options == {
            "ops": "nsf",
            "vsr_scale": 2.0,
            "fg_factor": 2,
            "encoder": "av1_nvenc",  # default av1 family, hw on
            "crf": 32,  # quality 5 on the av1_nvenc ladder
            "pix_fmt": "p010le",  # the av1 family encodes 10-bit
            "preset": "p7",  # the preset the 7c compress uses for nvenc
            "nr_intensity": 1.0,
            "nr_colour": 1.0,
            "nr_local_tone": 1.0,
            "nr_skin_structure": 1.0,
        }

    def test_nr_knobs_from_the_season_config(self):
        class Tuned(Cfg):
            dlss_nr_intensity = 1.5
            dlss_nr_local_tone = 0.5

        options = dlss_module.dlss_options(Tuned())
        assert options["nr_intensity"] == 1.5
        assert options["nr_local_tone"] == 0.5
        assert options["nr_colour"] == 1.0
        assert options["nr_skin_structure"] == 1.0

    def test_legacy_null_knobs_map_to_the_default(self):
        # configs stored while the knobs were optional carry null
        class LegacyNull(Cfg):
            dlss_nr_colour: float | None = None

        options = dlss_module.dlss_options(LegacyNull())
        assert options["nr_colour"] == 1.0

    def test_options_track_the_codec_settings(self):
        # the default codec settings enable hw acceleration, so the
        # intermediate follows the family's nvenc encoder
        options = dlss_module.dlss_options(Cfg())
        assert options["encoder"] == "av1_nvenc"
        assert options["crf"] == 32  # quality 5 on the av1_nvenc ladder
        assert options["pix_fmt"] == "p010le"
        assert options["preset"] == "p7"

    def test_options_fall_back_to_software_without_hw(self):
        ffmpeg_tools.set_codecs(config.CodecConfig(codec="x264", hw=False, quality=8))
        try:
            options = dlss_module.dlss_options(Cfg())
            assert options["encoder"] == "libx264"
            assert options["crf"] == 15  # quality 8 on the libx264 ladder
            # the h264 family stays 8-bit; its software preset is medium
            assert options["pix_fmt"] == "yuv420p"
            assert options["preset"] == "medium"
        finally:
            ffmpeg_tools.set_codecs(config.CodecConfig())

    def test_pix_fmt_matches_the_encoder_family(self):
        assert ffmpeg_tools.pix_fmt_for("libsvtav1") == "yuv420p10le"
        assert ffmpeg_tools.pix_fmt_for("libx265") == "yuv420p10le"
        assert ffmpeg_tools.pix_fmt_for("libx264") == "yuv420p"
        assert ffmpeg_tools.pix_fmt_for("unknown_encoder") == "yuv420p"


class TestEpisodeStateMachine:
    def test_first_run_backs_up_provider_and_writes_sidecar(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")
        assert dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        provider = provider_path(dirs)
        assert provider.is_file() and provider.read_bytes() == b"provider-render"
        enhanced = raw_path(dirs).read_bytes()
        assert enhanced.endswith(b"-enhanced")  # replaced by the fake pipeline
        # the pipeline ran from the provider backup, not the live raw file
        src, dst = fake_pipeline.calls[0]
        assert src == provider and dst.name.endswith(dlss_module.TMP_SUFFIX)
        record = json.loads(sidecar_path(dirs).read_text(encoding="utf-8"))
        assert record["options"] == dlss_module.dlss_options(Cfg())
        assert record["device"] == "cpu"
        assert record["output_sha256"] == dlss_module.file_sha256(raw_path(dirs))

    def test_second_run_skips(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert len(fake_pipeline.calls) == 1  # the skip ran no pipeline

    def test_changed_options_rerun_from_provider_backup(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)

        class Changed(Cfg):
            dlss_ops = "n"

        assert dlss_module.dlss_episode(Changed(), dirs, "e01", "cpu", False)
        assert len(fake_pipeline.calls) == 2
        # the second run enhanced from the provider backup again, never from
        # the first run's enhanced output (no double-enhancement)
        src, _ = fake_pipeline.calls[1]
        assert src == provider_path(dirs)
        assert src.read_bytes() == b"provider-render"

    def test_provider_rerender_becomes_new_backup(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        # a video re-render overwrote the enhanced raw with new provider bytes
        raw_path(dirs).write_bytes(b"re-rendered")
        assert dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert len(fake_pipeline.calls) == 2
        assert provider_path(dirs).read_bytes() == b"re-rendered"

    def test_watermarked_raw_keeps_the_backup_untouched(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw = raw_path(dirs)
        raw.write_bytes(b"provider-render")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        # the watermark burn replaced the enhanced raw with a marked copy and
        # wrote its sidecar; the dlss record now looks stale against it
        raw.write_bytes(b"burned-over-render")
        (dirs["raw"] / f"s01-e01.mp4{dlss_module.WATERMARK_SIDECAR_SUFFIX}").write_text(
            json.dumps({"output_sha256": dlss_module.file_sha256(raw)}),
            encoding="utf-8",
        )
        assert dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert len(fake_pipeline.calls) == 2
        src, _ = fake_pipeline.calls[1]
        # the watermark module explains the difference: the untouched backup
        # stays the source and is NOT overwritten by the marked raw
        assert src == provider_path(dirs)
        assert src.read_bytes() == b"provider-render"

    def test_genuine_rerender_still_replaces_the_backup(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw = raw_path(dirs)
        raw.write_bytes(b"provider-render")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        raw.write_bytes(b"re-rendered")
        # a watermark sidecar for an unrelated older sha must not confuse this
        (dirs["raw"] / f"s01-e01.mp4{dlss_module.WATERMARK_SIDECAR_SUFFIX}").write_text(
            json.dumps({"output_sha256": "stale-sha"}),
            encoding="utf-8",
        )
        assert dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert provider_path(dirs).read_bytes() == b"re-rendered"

    def test_force_redoes(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", True)
        assert len(fake_pipeline.calls) == 2

    def test_missing_render_skips(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        assert not dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert not fake_pipeline.calls

    def test_failed_pipeline_keeps_raw_untouched(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")

        def boom(src: Path, dst: Path, options: dict[str, Any], device: str) -> None:
            dst.write_bytes(b"half")
            raise RuntimeError("gpu out of memory")

        monkeypatch.setattr(dlss_module, "_run_pipeline", boom)
        with pytest.raises(RuntimeError):
            dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert raw_path(dirs).read_bytes() == b"provider-render"  # untouched

    def test_retry_clears_stale_tmp(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        tmp = dirs["raw"] / "s01-e01.mp4.dlss-tmp.mp4"
        tmp.write_bytes(b"half-written from an aborted run")
        raw_path(dirs).write_bytes(b"provider-render")
        provider = provider_path(dirs)
        assert dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        # the stale tmp content is gone: the fresh output replaced it and
        # then moved into place as the enhanced raw render
        assert not tmp.exists()
        assert raw_path(dirs).read_bytes() == b"provider-render-enhanced"
        assert provider.read_bytes() == b"provider-render"


class TestEpisodeEnhanced:
    def test_fresh_after_enhancement(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")
        options = dlss_module.dlss_options(Cfg())
        assert not dlss_module.episode_enhanced(dirs, options, "s01-e01.mp4")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)
        assert dlss_module.episode_enhanced(dirs, options, "s01-e01.mp4")

    def test_stale_when_options_change(self, tmp_path: Path, fake_pipeline: FakePipeline):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"provider-render")
        dlss_module.dlss_episode(Cfg(), dirs, "e01", "cpu", False)

        class Changed(Cfg):
            dlss_vsr_scale = 4.0

        options = dlss_module.dlss_options(Changed())
        assert not dlss_module.episode_enhanced(dirs, options, "s01-e01.mp4")

    def test_empty_file_name(self, tmp_path: Path):
        dirs = make_dirs(tmp_path)
        assert not dlss_module.episode_enhanced(dirs, {}, "")


class TestSeasonConfigValidation:
    def _season(self, tmp_path: Path, **extra: Any) -> Path:
        (tmp_path / "acc").mkdir(exist_ok=True)
        (tmp_path / "acc" / "config.json").write_text(json.dumps({"version": 1, "account": "acc"}), encoding="utf-8")
        path = tmp_path / "acc" / "s01"
        path.mkdir()
        data: dict[str, Any] = {"version": 1}
        data.update(extra)
        (path / "config.json").write_text(json.dumps(data), encoding="utf-8")
        return tmp_path

    @pytest.mark.parametrize(
        "patch",
        [
            {"dlss_ops": "nfq"},  # unknown op character
            {"dlss_ops": "nn"},  # repeated op
            {"dlss_ops": 5},  # wrong type
            {"dlss_vsr_scale": 0.5},  # below range
            {"dlss_vsr_scale": 4.5},  # above range
            {"dlss_vsr_scale": True},  # bool is not a scale
            {"dlss_fg_factor": 0},  # below range
            {"dlss_fg_factor": 9},  # above range
            {"dlss_fg_factor": 2.5},  # not whole
            {"dlss_nr_intensity": -0.5},  # below range
            {"dlss_nr_colour": 2.5},  # above range
            {"dlss_nr_local_tone": True},  # bool is not a number
        ],
    )
    def test_invalid_values_rejected(self, tmp_path: Path, patch: dict[str, Any]):
        root = self._season(tmp_path, **patch)
        with pytest.raises(config.ConfigError):
            config.load_season_config(root, "acc", "s01")

    def test_stored_dlss_crf_drops_out(self, tmp_path: Path):
        # the field was replaced by the project codecs settings: a season
        # config that still carries it loads without it (unknown key)
        root = self._season(tmp_path, dlss_crf=30)
        cfg = config.load_season_config(root, "acc", "s01")
        assert not hasattr(cfg, "dlss_crf")

    def test_valid_values_load(self, tmp_path: Path):
        root = self._season(
            tmp_path,
            dlss_ops="sf",
            dlss_vsr_scale=1.5,
            dlss_fg_factor=4,
            dlss_nr_intensity=1.5,
            dlss_nr_skin_structure=0,
        )
        cfg = config.load_season_config(root, "acc", "s01")
        assert (cfg.dlss_ops, cfg.dlss_vsr_scale) == ("sf", 1.5)
        assert cfg.dlss_fg_factor == 4
        assert cfg.dlss_nr_intensity == 1.5
        assert cfg.dlss_nr_colour == 1.0  # unset knobs load their default

    def test_empty_ops_disables(self, tmp_path: Path):
        root = self._season(tmp_path, dlss_ops="")
        assert config.load_season_config(root, "acc", "s01").dlss_ops == ""

    def test_string_scale_coerced_to_float(self, tmp_path: Path):
        # json allows 2 (int) for a float field; the loader normalises it
        root = self._season(tmp_path, dlss_vsr_scale=2)
        cfg = config.load_season_config(root, "acc", "s01")
        assert isinstance(cfg.dlss_vsr_scale, float)


class TestDeviceRename:
    def test_legacy_asr_device_key_still_loads(self, tmp_path: Path, monkeypatch):
        monkeypatch.delenv("SOCIALS_DEVICE", raising=False)
        monkeypatch.delenv("SOCIALS_ASR_DEVICE", raising=False)
        (tmp_path / "config.json").write_text(json.dumps({"version": 1, "llm": {}, "asr_device": "cuda"}), encoding="utf-8")
        assert config.load_project_config(tmp_path).device == "cuda"

    def test_new_device_key_and_env_override(self, tmp_path: Path, monkeypatch):
        (tmp_path / "config.json").write_text(json.dumps({"version": 1, "llm": {}, "device": "cpu"}), encoding="utf-8")
        monkeypatch.setenv("SOCIALS_DEVICE", "cuda")
        assert config.load_project_config(tmp_path).device == "cuda"
        monkeypatch.delenv("SOCIALS_DEVICE")
        assert config.load_project_config(tmp_path).device == "cpu"

    def test_project_config_round_trip(self, tmp_path: Path):
        (tmp_path / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        cfg = config.load_project_config(tmp_path)
        assert cfg.device == config.DEFAULT_DEVICE
        assert cfg.to_dict()["device"] == ""


class TestRunPipelineArgs:
    def test_argv_swap_builds_dlss_args(self, monkeypatch: pytest.MonkeyPatch):
        import dlss as dlss_mod

        seen: dict[str, Any] = {}

        def fake_dlss(args: Any) -> None:
            seen["input"] = args.input
            seen["ops"] = args.ops
            seen["device"] = args.device
            seen["codec"] = args.codec
            seen["crf"] = args.crf
            seen["pix_fmt"] = args.pix_fmt
            seen["preset"] = args.preset
            seen["vsr_scale"] = args.vsr_scale
            seen["fg_factor"] = args.fg_factor
            seen["nr_intensity"] = args.nr_intensity
            seen["nr_colour"] = args.nr_colour
            seen["nr_local_tone"] = args.nr_local_tone

        monkeypatch.setattr(dlss_mod, "dlss", fake_dlss)
        sentinel = ["pytest", "argv"]
        monkeypatch.setattr("sys.argv", sentinel)
        dlss_module._run_pipeline(
            Path("/tmp/in.mp4"),
            Path("/tmp/out.mp4"),
            {
                "ops": "s",
                "vsr_scale": 4.0,
                "fg_factor": 4,
                "encoder": "libx264",
                "crf": 20,
                "pix_fmt": "yuv420p",
                "preset": "medium",
                "nr_intensity": 2.5,
                "nr_colour": None,  # unset knob: the flag is not passed at all
                "nr_local_tone": None,
                "nr_skin_structure": None,
            },
            "cpu",
        )
        assert seen == {
            "input": "/tmp/in.mp4",
            "ops": "s",
            "device": "cpu",
            "codec": "libx264",
            "crf": 20,
            "pix_fmt": "yuv420p",
            "preset": "medium",
            "vsr_scale": 4.0,
            "fg_factor": 4,
            "nr_intensity": 2.5,
            "nr_colour": 1.0,  # dlss module default: no --nr-colour flag
            "nr_local_tone": None,
        }
        import sys

        assert sys.argv is sentinel  # the original argv is restored


class TestWorkflowGlue:
    def test_disabled_ops_is_a_noop(self, tmp_path: Path):
        (tmp_path / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        root = self._season(tmp_path, dlss_ops="")
        # nothing to do = nothing generated: EXIT_REUSED
        assert dlss_module.dlss_workflow(root, "acc", "s01", False, "") == dlss_module.config.EXIT_REUSED

    def test_unknown_episode_raises(self, tmp_path: Path):
        root = self._season(tmp_path)
        dirs = config.season_dirs(root, "acc", "s01")
        dirs["analysis"].mkdir(parents=True, exist_ok=True)
        (dirs["analysis"] / "episodes.json").write_text(
            json.dumps({"version": 1, "episodes": [{"id": "e01", "start": 0, "end": 15}]}),
            encoding="utf-8",
        )
        with pytest.raises(config.ConfigError):
            dlss_module.dlss_workflow(root, "acc", "s01", False, "e99")

    def test_ungenerated_episode_skipped(self, tmp_path: Path, fake_pipeline: FakePipeline):
        root = self._season(tmp_path)
        dirs = config.season_dirs(root, "acc", "s01")
        dirs["analysis"].mkdir(parents=True, exist_ok=True)
        (dirs["analysis"] / "episodes.json").write_text(
            json.dumps({"version": 1, "episodes": [{"id": "e01", "start": 0, "end": 15}]}),
            encoding="utf-8",
        )
        # empty manifest: nothing generated yet -> nothing enhanced: EXIT_REUSED
        video_tools.save_manifest(dirs, video_tools.Manifest())
        assert dlss_module.dlss_workflow(root, "acc", "s01", False, "") == dlss_module.config.EXIT_REUSED
        assert not fake_pipeline.calls

    def _season(self, tmp_path: Path, **extra: Any) -> Path:
        (tmp_path / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        (tmp_path / "acc").mkdir(exist_ok=True)
        (tmp_path / "acc" / "config.json").write_text(json.dumps({"version": 1, "account": "acc"}), encoding="utf-8")
        path = tmp_path / "acc" / "s01"
        path.mkdir(exist_ok=True)
        data: dict[str, Any] = {"version": 1}
        data.update(extra)
        (path / "config.json").write_text(json.dumps(data), encoding="utf-8")
        return tmp_path
