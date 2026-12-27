"""Unit tests for the watermark burn-in step (app/watermark.py).

The ffmpeg pass needs the binary; these tests exercise the options mapping,
the sidecar freshness check, the seeded-random placement, the burn argv, and
the per-episode skip/backup/re-burn paths against a fake `run`.
"""

# fixtures shadow module names, signature-mirroring fakes ignore params, and
# the seeded-placement test pokes a module-private seam on purpose
# pylint: disable=redefined-outer-name,unused-argument,protected-access

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app import config
from app import ffmpeg as ffmpeg_tools
from app import watermark as wm


class Cfg:
    """Season config stand-in carrying only the watermark fields."""

    season = "s01"
    watermark_enabled = True
    watermark_image = "image/watermark.png"
    watermark_position = "bottom/right"
    watermark_scale = 0.1
    watermark_opacity = 0.5
    watermark_padding = 0.0


def make_dirs(tmp_path: Path) -> dict[str, Path]:
    dirs = {
        "base": tmp_path,
        "image": tmp_path / "image",
        "raw": tmp_path / "video" / "raw",
    }
    for key in ("image", "raw"):
        dirs[key].mkdir(parents=True, exist_ok=True)
    return dirs


def raw_path(dirs: dict[str, Path], episode: str = "e01") -> Path:
    return dirs["raw"] / f"s01-{episode}.mp4"


def provider_path(dirs: dict[str, Path], episode: str = "e01") -> Path:
    return dirs["raw"] / f"s01-{episode}.mp4{wm.PROVIDER_SUFFIX}"


def sidecar_path(dirs: dict[str, Path], episode: str = "e01") -> Path:
    return dirs["raw"] / f"s01-{episode}.mp4{wm.SIDECAR_SUFFIX}"


def image_path(dirs: dict[str, Path]) -> Path:
    img = dirs["image"] / "watermark.png"
    img.write_bytes(b"\x89PNG-fake")
    return img


class FakeRun:
    """Records the ffmpeg argv and appends a byte to the dst file."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], summary: str = "") -> None:
        self.calls.append(argv)
        # the last argv element is the dst path
        dst = Path(argv[-1])
        dst.write_bytes(b"burned")


@pytest.fixture()
def fake_run(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun()
    monkeypatch.setattr(ffmpeg_tools, "run", fake)
    monkeypatch.setattr(ffmpeg_tools, "dlss_encode", lambda: ("libx264", 23))
    return fake


class TestWatermarkOptions:
    def test_maps_season_fields(self):
        options = wm.watermark_options(Cfg())
        assert options == {
            "image": "image/watermark.png",
            "position": "bottom/right",
            "scale": 0.1,
            "opacity": 0.5,
            "padding": 0.0,
        }

    def test_coerces_scale_and_opacity_to_float(self):
        class IntCfg(Cfg):
            watermark_scale = 0  # type: ignore[assignment]

        options = wm.watermark_options(IntCfg())
        assert options["scale"] == 0.0
        assert isinstance(options["scale"], float)


class TestConfigValidation:
    def test_padding_out_of_range_rejected(self):
        with pytest.raises(config.ConfigError):
            config._validate_season_fields(Path("x"), {"watermark_padding": 0.5})

    def test_padding_within_range_accepted(self):
        config._validate_season_fields(Path("x"), {"watermark_padding": 0.05})

    def test_scale_rejected_above_full_width(self):
        with pytest.raises(config.ConfigError):
            config._validate_season_fields(Path("x"), {"watermark_scale": 1.5})

    def test_scale_of_full_width_accepted(self):
        config._validate_season_fields(Path("x"), {"watermark_scale": 1.0})


class TestRandomPosition:
    def test_is_stable_for_a_seed(self):
        assert wm._random_position("name") == wm._random_position("name")

    def test_stays_inside_the_frame(self):
        # the percentages feed (W-w)*pct/100 and (H-h)*pct/100, so anything
        # above 100 would push the overlay past the frame (overlay never clamps)
        for seed in ("a", "b", "s01-e99.mp4"):
            x, y = wm._random_position(seed)
            assert 0 <= x <= 100
            assert 0 <= y <= 100


class TestBurnArgv:
    def test_fixed_position_builds_overlay_filter(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.1, "position": "top/left"}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        argv = fake_run.calls[0]
        # single ffmpeg pass: src + image inputs, overlay filter, no audio
        assert argv.count("-i") == 2
        filter_complex = argv[argv.index("-filter_complex") + 1]
        assert "overlay" in filter_complex
        assert "-an" in argv

    def test_padding_insets_the_anchored_edges(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.1, "position": "bottom/right", "padding": 0.05}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        filter_complex = fake_run.calls[0]
        filter_complex = filter_complex[filter_complex.index("-filter_complex") + 1]
        # the mark keeps clear of both anchored edges
        assert "W-w-main_w*0.05" in filter_complex
        assert "H-h-main_h*0.05" in filter_complex

    def test_zero_padding_keeps_the_plain_expressions(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.1, "position": "bottom/right", "padding": 0.0}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        argv = fake_run.calls[0]
        filter_complex = argv[argv.index("-filter_complex") + 1]
        assert "overlay=W-w:H-h" in filter_complex

    def test_scale_is_a_plain_fraction_of_the_width(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.25, "position": "top/left"}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        filter_complex = fake_run.calls[0]
        filter_complex = filter_complex[filter_complex.index("-filter_complex") + 1]
        # scale is the width fraction itself: 0.25 -> iw*0.25, never /100
        assert "scale2ref=w='iw*0.25':h=-2" in filter_complex

    def test_random_position_uses_seeded_percent(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.1, "position": "random"}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        argv = fake_run.calls[0]
        filter_complex = argv[argv.index("-filter_complex") + 1]
        # the random variant keeps the mark inside the frame via the min()
        # width; scale2ref is the only filter that accepts the main_w var here
        assert "scale2ref=w='min(iw,main_w*0.1)':h=-2" in filter_complex

    def test_scaled_mark_and_render_pads_feed_the_overlay(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.1, "position": "center"}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        filter_complex = fake_run.calls[0]
        filter_complex = filter_complex[filter_complex.index("-filter_complex") + 1]
        # scale2ref pad 0 is the scaled mark, pad 1 the untouched render;
        # BOTH pads must be consumed, main first into the overlay
        assert "[0:v]scale2ref=" in filter_complex
        assert "[wm][mv];" in filter_complex
        assert "[mv][wm]overlay=" in filter_complex

    def test_opacity_applies_an_alpha_step(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.1, "opacity": 0.3, "position": "center"}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        filter_complex = fake_run.calls[0]
        filter_complex = filter_complex[filter_complex.index("-filter_complex") + 1]
        # below full opacity the mark carries an explicit alpha step
        assert "format=rgba,colorchannelmixer=aa=0.3[wm0];" in filter_complex
        assert "[wm0][0:v]scale2ref=" in filter_complex

    def test_full_opacity_omits_the_alpha_step(self, tmp_path: Path, fake_run: FakeRun):
        src, dst, image = tmp_path / "s.mp4", tmp_path / "d.mp4", tmp_path / "w.png"
        src.write_bytes(b"x")
        image.write_bytes(b"y")
        options = {"scale": 0.1, "opacity": 1.0, "position": "center"}
        wm.burn_watermark(src, dst, image, options, seed="e01")
        filter_complex = fake_run.calls[0]
        filter_complex = filter_complex[filter_complex.index("-filter_complex") + 1]
        assert "colorchannelmixer" not in filter_complex
        assert "[1:v][0:v]scale2ref=" in filter_complex


class TestEpisodeWatermarked:
    def test_false_when_raw_missing(self, tmp_path: Path):
        dirs = make_dirs(tmp_path)
        assert wm.episode_watermarked(dirs, wm.watermark_options(Cfg()), "s01-e01.mp4") is False

    def test_true_when_sidecar_matches(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        cfg = Cfg()
        image_path(dirs)
        raw = raw_path(dirs)
        raw.write_bytes(b"render")
        assert wm.watermark_episode(cfg, dirs, "e01", force=False) is True
        # a second identical run is skipped via the sidecar and re-burns nothing
        calls_before = len(fake_run.calls)
        assert wm.episode_watermarked(dirs, wm.watermark_options(cfg), "s01-e01.mp4") is True
        assert wm.watermark_episode(cfg, dirs, "e01", force=False) is True
        assert len(fake_run.calls) == calls_before

    def test_stale_sidecar_forces_reburn(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        cfg = Cfg()
        image_path(dirs)
        raw = raw_path(dirs)
        raw.write_bytes(b"render")
        wm.watermark_episode(cfg, dirs, "e01", force=False)
        # a provider re-render replaced the raw: the sidecar no longer matches
        raw.write_bytes(b"new-render")
        assert wm.episode_watermarked(dirs, wm.watermark_options(cfg), "s01-e01.mp4") is False


class TestWatermarkEpisode:
    def test_disabled_returns_false(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)

        class OffCfg(Cfg):
            watermark_enabled = False  # type: ignore[assignment]

        raw_path(dirs).write_bytes(b"render")
        assert wm.watermark_episode(OffCfg(), dirs, "e01", force=False) is False
        assert fake_run.calls == []

    def test_missing_image_returns_false(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        raw_path(dirs).write_bytes(b"render")
        # watermark.png not written -> image path missing
        assert wm.watermark_episode(Cfg(), dirs, "e01", force=False) is False
        assert fake_run.calls == []

    def test_backs_up_provider_original(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        cfg = Cfg()
        image_path(dirs)
        raw = raw_path(dirs)
        raw.write_bytes(b"provider-render")
        wm.watermark_episode(cfg, dirs, "e01", force=False)
        # the burn source is the provider backup; the raw now carries the mark
        assert provider_path(dirs).is_file()
        assert provider_path(dirs).read_bytes() == b"provider-render"
        assert raw.read_bytes() == b"burned"
        assert sidecar_path(dirs).is_file()

    def test_reburns_from_provider_backup_not_double(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        cfg = Cfg()
        image_path(dirs)
        raw = raw_path(dirs)
        raw.write_bytes(b"provider-render")
        wm.watermark_episode(cfg, dirs, "e01", force=False)
        # force re-burn reads the provider backup again, so the result is the
        # single-pass burn, never the previous overlaid render
        wm.watermark_episode(cfg, dirs, "e01", force=True)
        assert raw.read_bytes() == b"burned"


def burn_source(argv: list[str]) -> Path:
    """The first ffmpeg input of a burn pass (the burn source)."""
    return Path(argv[argv.index("-i") + 1])


class TestBurnSource:
    """The burn source must never discard a dlss enhancement or double-burn."""

    def premark_path(self, dirs: dict[str, Path], episode: str = "e01") -> Path:
        return dirs["raw"] / f"s01-{episode}.mp4{wm.PREMARK_SUFFIX}"

    def write_dlss_record(self, dirs: dict[str, Path], episode: str = "e01") -> None:
        raw = raw_path(dirs)
        record = {
            "options": {"ops": "nsf"},
            "provider_sha256": wm.file_sha256(provider_path(dirs)),
            "output_sha256": wm.file_sha256(raw),
            "device": "cpu",
        }
        sidecar = dirs["raw"] / f"s01-{episode}.mp4.dlss.json"
        sidecar.write_text(json.dumps(record), encoding="utf-8")

    def test_burns_from_dlss_enhanced_raw_and_saves_premark(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        cfg = Cfg()
        image_path(dirs)
        provider_path(dirs).write_bytes(b"provider-original")
        raw = raw_path(dirs)
        raw.write_bytes(b"enhanced-render")
        self.write_dlss_record(dirs)
        assert wm.watermark_episode(cfg, dirs, "e01", force=False) is True
        # the enhanced render - not the provider original - is the burn source
        assert burn_source(fake_run.calls[0]) == raw
        # the unwatermarked source is preserved for later re-burns
        assert self.premark_path(dirs).read_bytes() == b"enhanced-render"
        assert raw.read_bytes() == b"burned"

    def test_reburn_after_options_change_uses_premark(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        image_path(dirs)
        provider_path(dirs).write_bytes(b"provider-original")
        raw = raw_path(dirs)
        raw.write_bytes(b"enhanced-render")
        self.write_dlss_record(dirs)
        wm.watermark_episode(Cfg(), dirs, "e01", force=False)

        class ChangedCfg(Cfg):
            watermark_scale = 0.2  # type: ignore[assignment]

        # the raw now carries the watermark: the re-burn must read the saved
        # unwatermarked premark, never the already-marked raw
        wm.watermark_episode(ChangedCfg(), dirs, "e01", force=True)
        assert burn_source(fake_run.calls[-1]) == self.premark_path(dirs)

    def test_provider_rerender_replaces_backup_and_sources_it(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        cfg = Cfg()
        image_path(dirs)
        raw = raw_path(dirs)
        raw.write_bytes(b"first-render")
        wm.watermark_episode(cfg, dirs, "e01", force=False)
        # a provider re-render replaced the raw under the sidecar
        raw.write_bytes(b"second-render")
        wm.watermark_episode(cfg, dirs, "e01", force=False)
        # the new render is the untouched original now and the burn source
        assert provider_path(dirs).read_bytes() == b"second-render"
        assert burn_source(fake_run.calls[-1]) == raw

    def test_missing_backup_restored_from_premark(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        image_path(dirs)
        provider_path(dirs).write_bytes(b"provider-original")
        raw = raw_path(dirs)
        raw.write_bytes(b"enhanced-render")
        self.write_dlss_record(dirs)
        wm.watermark_episode(Cfg(), dirs, "e01", force=False)
        # a manual cleanup removed the provider backup while the raw already
        # carries the mark: the surviving premark is the untouched source, so
        # it must be restored as the backup instead of baking the mark into
        # the "original" by copying the marked raw
        provider_path(dirs).unlink()
        wm.watermark_episode(Cfg(), dirs, "e01", force=True)
        assert provider_path(dirs).read_bytes() == b"enhanced-render"
        assert burn_source(fake_run.calls[-1]) == self.premark_path(dirs)

    def test_missing_backup_without_premark_copies_the_raw(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        image_path(dirs)
        raw = raw_path(dirs)
        raw.write_bytes(b"provider-render")
        wm.watermark_episode(Cfg(), dirs, "e01", force=False)
        provider_path(dirs).unlink()
        # no premark survives, so the only available copy is the (marked) raw
        wm.watermark_episode(Cfg(), dirs, "e01", force=True)
        assert provider_path(dirs).is_file()
        assert provider_path(dirs).read_bytes() == b"burned"

    def test_plain_render_burns_from_provider_backup(self, tmp_path: Path, fake_run: FakeRun):
        dirs = make_dirs(tmp_path)
        cfg = Cfg()
        image_path(dirs)
        raw = raw_path(dirs)
        raw.write_bytes(b"provider-render")
        wm.watermark_episode(cfg, dirs, "e01", force=False)
        # no dlss record: the provider original stays the burn source
        assert provider_path(dirs).is_file()
        assert burn_source(fake_run.calls[0]) == provider_path(dirs)
