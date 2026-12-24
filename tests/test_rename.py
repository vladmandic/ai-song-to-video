"""Unit tests for the season rename/remap workflow (socials rename)."""

# pylint: disable=redefined-outer-name,protected-access

import json
from pathlib import Path

import pytest
from app.config import ConfigError, save_config
from app.rename import remap_season


@pytest.fixture
def season_tree(tmp_path: Path) -> Path:
    """A minimal initialized season layout named 's01' with a few artifacts."""
    base = tmp_path / "acc" / "s01"
    (base / "audio" / "analysis").mkdir(parents=True)
    (base / "prompt").mkdir(parents=True)
    (base / "video" / "raw").mkdir(parents=True)
    (base / "audio" / "acc-s01-song.mp3").write_bytes(b"song")
    (base / "audio" / "analysis" / "episodes.json").write_text("{}", encoding="utf-8")
    (base / "prompt" / "s01-e01.txt").write_text("prompt", encoding="utf-8")
    (base / "prompt" / "s01-e01.caption.txt").write_text("caption", encoding="utf-8")
    (base / "prompt" / "s01-summary.json").write_text("{}", encoding="utf-8")
    (base / "video" / "raw" / "s01-e01.mp4").write_bytes(b"raw")
    (base / "video" / "s01-e01.mp4").write_bytes(b"vid")
    manifest = {
        "version": 1,
        "entries": {
            "e01": {
                "id": "e01",
                "prompt_file": "s01-e01.txt",
                "file": "s01-e01.mp4",
                "music_segment": "e01-000000.00-000016.00.mp3",
                "wire_request": "s01-e01.request.json",
                "wire_response": "s01-e01.response.json",
            }
        },
    }
    save_config(base / "video" / "manifest.json", manifest)
    save_config(
        base / "config.json",
        {"version": 1, "account": "acc", "season": "s01", "song_file": "acc-s01-song.mp3"},
    )
    return tmp_path


def test_remap_season_moves_and_renames(season_tree: Path) -> None:
    remap_season(season_tree, "acc", "s01", "full")
    base = season_tree / "acc" / "full"
    assert base.is_dir()
    # files embed the new season id now
    assert (base / "audio" / "acc-full-song.mp3").is_file()
    assert (base / "prompt" / "full-e01.txt").is_file()
    assert (base / "prompt" / "full-e01.caption.txt").is_file()
    assert (base / "prompt" / "full-summary.json").is_file()
    assert (base / "video" / "full-e01.mp4").is_file()
    assert (base / "video" / "raw" / "full-e01.mp4").is_file()
    # config + manifest point at the new id; unchanged values stay untouched
    cfg = json.loads((base / "config.json").read_text(encoding="utf-8"))
    assert cfg["season"] == "full"
    assert cfg["song_file"] == "acc-full-song.mp3"
    manifest = json.loads((base / "video" / "manifest.json").read_text(encoding="utf-8"))
    entry = manifest["entries"]["e01"]
    assert entry["prompt_file"] == "full-e01.txt"
    assert entry["file"] == "full-e01.mp4"
    assert entry["music_segment"] == "e01-000000.00-000016.00.mp3"
    assert entry["wire_response"] == "full-e01.response.json"


def test_remap_season_moved_skips_directory_move(season_tree: Path) -> None:
    # simulate a hand rename: directory moved, everything inside still s01
    import shutil

    shutil.move(str(season_tree / "acc" / "s01"), str(season_tree / "acc" / "test"))
    remap_season(season_tree, "acc", "s01", "test", moved=True)
    base = season_tree / "acc" / "test"
    assert (base / "prompt" / "test-e01.txt").is_file()
    cfg = json.loads((base / "config.json").read_text(encoding="utf-8"))
    assert cfg["season"] == "test"


def test_remap_season_missing_source(season_tree: Path) -> None:
    with pytest.raises(ConfigError):
        remap_season(season_tree, "acc", "s99", "zz9")


def test_remap_season_target_exists(season_tree: Path) -> None:
    (season_tree / "acc" / "zz9").mkdir()
    with pytest.raises(ConfigError):
        remap_season(season_tree, "acc", "s01", "zz9")
