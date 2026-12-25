"""Unit tests for media tooling: stem separation, video concat, 7c encoders."""

# fixture params are used for their sys.modules side effects, not by name
# pylint: disable=unused-argument,redefined-outer-name

from __future__ import annotations

import sys
import types
from collections.abc import Callable

import pytest
from app import ffmpeg as ffmpeg_tools
from app.config import CodecConfig


class FakeDemucs:
    instances = 0

    def __init__(self, **kwargs: object) -> None:
        FakeDemucs.instances += 1
        self._saved: dict[str, object] = {}

    def __call__(self, _song: str) -> list[dict[str, object]]:
        return [{"type": name, "waveform": None} for name in ("vocals", "drums", "bass", "other")]

    def save(self, target: str, _waveform: object, _sr: int, mode: str = "") -> None:
        from pathlib import Path

        Path(target).write_bytes(b"stem")
        self._saved[target] = mode


@pytest.fixture()
def fake_demucs(monkeypatch: pytest.MonkeyPatch) -> type[FakeDemucs]:
    """Stub torch + src.split.Demucs so separate_stems needs no ML deps."""
    FakeDemucs.instances = 0
    torch = types.ModuleType("torch")
    torch.device = lambda value: value  # type: ignore[attr-defined]
    torch.Tensor = object  # type: ignore[attr-defined]
    split = types.ModuleType("src.split")
    split.Demucs = FakeDemucs  # type: ignore[attr-defined]
    src = types.ModuleType("src")
    src.split = split  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "src", src)
    monkeypatch.setitem(sys.modules, "src.split", split)
    return FakeDemucs


def test_separate_stems_caches_when_all_exist(tmp_path, fake_demucs) -> None:
    from app import asr

    song = tmp_path / "song.mp3"
    song.write_bytes(b"audio")
    for stem in ("vocals", "drums", "bass", "other"):
        (tmp_path / f"song-{stem}.mp3").write_bytes(b"old")
    result = asr.separate_stems(song, tmp_path, "song", "cpu", compile_model=False)
    assert result["vocals"].is_file()
    assert FakeDemucs.instances == 0  # nothing missing: no demucs pass


def test_separate_stems_redo_reruns_present_stems(tmp_path, fake_demucs) -> None:
    """A swapped song must re-separate even when every stem name still exists."""
    from app import asr

    song = tmp_path / "song.mp3"
    song.write_bytes(b"audio")
    for stem in ("vocals", "drums", "bass", "other"):
        (tmp_path / f"song-{stem}.mp3").write_bytes(b"old")
    result = asr.separate_stems(song, tmp_path, "song", "cpu", compile_model=False, redo=True)
    assert FakeDemucs.instances == 1  # all stems re-separated despite existing
    assert result["vocals"].is_file()
    assert result["vocals"].read_bytes() == b"stem"  # replaced, not cached


def test_separate_stems_missing_only_separates_missing(tmp_path, fake_demucs) -> None:
    from app import asr

    song = tmp_path / "song.mp3"
    song.write_bytes(b"audio")
    for stem in ("vocals", "drums", "bass"):
        (tmp_path / f"song-{stem}.mp3").write_bytes(b"old")
    asr.separate_stems(song, tmp_path, "song", "cpu", compile_model=False)
    assert FakeDemucs.instances == 1
    assert (tmp_path / "song-other.mp3").is_file()


def test_concat_single_part_copies_and_keeps_source(tmp_path, monkeypatch) -> None:
    """One episode must not MOVE its video into <season>-full.mp4: the manifest
    and artifact viewer keep referencing the original episode file."""
    monkeypatch.setattr(ffmpeg_tools, "ensure_available", lambda: "ffmpeg")
    part = tmp_path / "s01-e01.mp4"
    part.write_bytes(b"video")
    out = ffmpeg_tools.concat_videos([part], tmp_path / "s01-full.mp4")
    assert out.read_bytes() == b"video"
    assert part.read_bytes() == b"video"  # still in place


def test_concat_empty_raises() -> None:
    with pytest.raises(ValueError, match="no paths"):
        ffmpeg_tools.concat_videos([], __import__("pathlib").Path("/unused"))


def test_quality_ladder_is_fully_covered_and_monotonic() -> None:
    """Every encoder has one rate per quality step, best quality = lowest rate."""
    for encoder, ladder in ffmpeg_tools._QUALITY.items():  # pylint: disable=protected-access
        assert len(ladder) == 11, encoder
        assert all(isinstance(value, int) for value in ladder), encoder
        assert ladder == sorted(ladder, reverse=True), encoder
        assert encoder in ffmpeg_tools._PIX_FMT, encoder  # pylint: disable=protected-access


def test_codec_family_encoders() -> None:
    """Each codec family maps to exactly one hardware + one software encoder."""
    codecs = ffmpeg_tools._CODECS  # pylint: disable=protected-access
    assert codecs["av1"] == ("av1_nvenc", "libsvtav1", "av1")
    assert codecs["x265"] == ("hevc_nvenc", "libx265", "hevc")
    assert codecs["x264"] == ("h264_nvenc", "libx264", "h264")
    assert all(ffmpeg_tools.final_codec_name(c) == name for c, (_, _, name) in codecs.items())


def test_compress_args_maps_quality_and_family(tmp_path) -> None:
    """The 0-10 slider picks the encoder rate; every encoder gets its own flags."""
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    ladders = ffmpeg_tools._QUALITY  # pylint: disable=protected-access
    pix_fmts = ffmpeg_tools._PIX_FMT  # pylint: disable=protected-access
    for encoder, ladder in ladders.items():
        flags = ffmpeg_tools.compress_args(src, out, encoder, quality=0)
        assert flags[flags.index("-c:v") + 1] == encoder
        # quality 0 is the highest rate in every ladder
        rate = "-cq" if encoder.endswith("_nvenc") else "-crf"
        assert flags[flags.index(rate) + 1] == str(ladder[0])
        assert flags[flags.index("-pix_fmt") + 1] == pix_fmts[encoder]


def test_encoder_for_falls_back_without_hardware(monkeypatch: pytest.MonkeyPatch) -> None:
    """hw off never probes for and never returns a hardware encoder."""
    both = (
        "-encoders output:\n V....D av1_nvenc  NVIDIA NVENC av1 encoder (codec av1)\n"
        " V..... libsvtav1  SVT-AV1 (codec av1)\n"
    )
    software_only = "-encoders output:\n V..... libsvtav1  SVT-AV1 (codec av1)\n"
    none = "-encoders output:\n V..... mpeg4  MPEG4 (codec mpeg4)\n"
    monkeypatch.setattr(ffmpeg_tools, "ensure_available", lambda: "ffmpeg")
    cases = (
        (both, True, "av1_nvenc"),
        (both, False, "libsvtav1"),  # hardware off
        (software_only, True, "libsvtav1"),  # hardware on, no nvenc: falls back
        (none, True, None),  # nothing usable at all
    )
    for listing, hw, expected in cases:
        monkeypatch.setattr(ffmpeg_tools, "_ENCODER_CACHE", {})  # fresh probe state
        monkeypatch.setattr(ffmpeg_tools, "run", _fake_listing(listing))
        ffmpeg_tools.set_codecs(CodecConfig(hw=hw))
        if expected is None:
            with pytest.raises(ffmpeg_tools.FfmpegError, match="no encoder found"):
                ffmpeg_tools.encoder_for("av1")
        else:
            assert ffmpeg_tools.encoder_for("av1") == expected


def _fake_listing(listing: str) -> Callable[..., str]:
    """A fake run() answering -encoders listings (bound, so no loop capture)."""

    def fake_run(*args: object, **kwargs: object) -> str:
        return listing

    return fake_run
