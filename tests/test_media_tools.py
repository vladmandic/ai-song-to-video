"""Unit tests for media tooling: stem-separation caching and video concat."""

# fixture params are used for their sys.modules side effects, not by name
# pylint: disable=unused-argument,redefined-outer-name

from __future__ import annotations

import sys
import types

import pytest
from app import ffmpeg as ffmpeg_tools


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
