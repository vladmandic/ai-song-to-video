"""Unit tests for the finalize workflow (app/finalize.py): the 7b/7c/7d
post-processing split out of the video workflow."""

# signature-mirroring fakes and fixture params intentionally ignore their names
# pylint: disable=unused-argument

from __future__ import annotations

import json
from typing import Any

from app import finalize as finalize_module
from app import video as video_module
from app.video import EpisodeEntry


class TestNeedsCompress:
    def test_pending_with_file(self):
        entry = EpisodeEntry(id="e01", file="f.mp4", compress="pending")
        assert finalize_module.needs_compress(entry)

    def test_failed_with_file(self):
        entry = EpisodeEntry(id="e01", file="f.mp4", compress="failed")
        assert finalize_module.needs_compress(entry)

    def test_done(self):
        entry = EpisodeEntry(id="e01", file="f.mp4", compress="done")
        assert not finalize_module.needs_compress(entry)

    def test_pending_without_file(self):
        entry = EpisodeEntry(id="e01", file="", compress="pending")
        assert not finalize_module.needs_compress(entry)  # nothing generated yet


class TestNeedsFinalize:
    def _dirs(self, tmp_path):
        return {"video": tmp_path}

    def test_not_generated(self, tmp_path):
        entry = EpisodeEntry(id="e01", compress="pending")
        assert not finalize_module.needs_finalize(entry, tmp_path / "f.mp4", False)

    def test_pending_compress(self, tmp_path):
        entry = EpisodeEntry(id="e01", status="completed", file="f.mp4", compress="pending")
        assert finalize_module.needs_finalize(entry, tmp_path / "f.mp4", False)

    def test_done_with_final_file_is_skipped(self, tmp_path, monkeypatch):
        (tmp_path / "f.mp4").write_bytes(b"final")
        entry = EpisodeEntry(id="e01", status="completed", file="f.mp4", compress="done")
        monkeypatch.setattr(video_module, "is_final", lambda _p: True)
        assert not finalize_module.needs_finalize(entry, tmp_path / "f.mp4", False)

    def test_done_missing_artifact_redoes(self, tmp_path, monkeypatch):
        entry = EpisodeEntry(id="e01", status="completed", file="f.mp4", compress="done")
        monkeypatch.setattr(video_module, "is_final", lambda _p: True)
        assert finalize_module.needs_finalize(entry, tmp_path / "f.mp4", False)

    def test_done_but_codec_changed_redoes(self, tmp_path, monkeypatch):
        (tmp_path / "f.mp4").write_bytes(b"old-codec")
        entry = EpisodeEntry(id="e01", status="completed", file="f.mp4", compress="done")
        monkeypatch.setattr(video_module, "is_final", lambda _p: False)
        assert finalize_module.needs_finalize(entry, tmp_path / "f.mp4", False)

    def test_force_redoes_anything(self, tmp_path):
        entry = EpisodeEntry(id="e01", status="completed", file="f.mp4", compress="done")
        assert finalize_module.needs_finalize(entry, tmp_path / "f.mp4", True)


class TestFinalizeEpisode:
    """finalize_episode() state machine: delivery, raw-pruned recovery, shortcuts."""

    class Cfg:
        season = "s01"
        song_file = "song.mp3"

    def _dirs(self, tmp_path) -> dict:
        dirs = {"audio": tmp_path, "video": tmp_path, video_module.RAW_DIR: tmp_path / "raw"}
        dirs[video_module.RAW_DIR].mkdir()
        return dirs

    def test_no_segment_no_raw_marks_failed(self, tmp_path) -> None:
        entry = EpisodeEntry(id="e01", file="s01-e01.mp4")
        finalize_module.finalize_episode(self.Cfg(), self._dirs(tmp_path), entry, "e01", [], False)
        assert entry.compress == "failed"

    def test_no_segment_delivers_raw_pending(self, tmp_path) -> None:
        dirs = self._dirs(tmp_path)
        (dirs[video_module.RAW_DIR] / "s01-e01.mp4").write_bytes(b"raw")
        entry = EpisodeEntry(id="e01", file="s01-e01.mp4")
        finalize_module.finalize_episode(self.Cfg(), dirs, entry, "e01", [], False)
        assert entry.compress == "pending"
        # the artifact now exists in video/ even though the segment is missing
        assert (tmp_path / "s01-e01.mp4").read_bytes() == b"raw"

    def test_raw_pruned_recovers_from_delivered(self, tmp_path, monkeypatch) -> None:
        # raw/ was cleaned after an earlier delivery: the compress must run
        # from the delivered file instead of sticking at "raw file missing"
        dirs = self._dirs(tmp_path)
        delivered = tmp_path / "s01-e01.mp4"
        delivered.write_bytes(b"h264")
        (tmp_path / "s01-e01.mp3").write_bytes(b"seg")  # the segment exists now
        episodes = [{"id": "e01", "file": "s01-e01.mp3"}]
        entry = EpisodeEntry(id="e01", file="s01-e01.mp4")
        calls: list[str] = []
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_video_codec", lambda p: "h264")
        monkeypatch.setattr(
            video_module.ffmpeg_tools,
            "mux_audio",
            lambda src, seg, out: (calls.append("mux"), out.write_bytes(b"muxed"), out)[2],
        )
        monkeypatch.setattr(
            video_module.ffmpeg_tools,
            "compress",
            lambda src, out, codec="": (calls.append("compress"), out.write_bytes(b"av1"), out)[2],
        )
        finalize_module.finalize_episode(self.Cfg(), dirs, entry, "e01", episodes, False)
        assert entry.compress == "done"
        assert delivered.read_bytes() == b"av1"
        assert calls == ["mux", "compress"]

    def test_delivered_already_final_marks_done(self, tmp_path, monkeypatch) -> None:
        dirs = self._dirs(tmp_path)
        delivered = tmp_path / "s01-e01.mp4"
        delivered.write_bytes(b"av1")
        (tmp_path / "s01-e01.mp3").write_bytes(b"seg")
        episodes = [{"id": "e01", "file": "s01-e01.mp3"}]
        entry = EpisodeEntry(id="e01", file="s01-e01.mp4", compress="failed")
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_video_codec", lambda p: "av1")
        finalize_module.finalize_episode(self.Cfg(), dirs, entry, "e01", episodes, False)
        assert entry.compress == "done"

    def test_no_compress_marks_skipped(self, tmp_path, monkeypatch) -> None:
        dirs = self._dirs(tmp_path)
        (dirs[video_module.RAW_DIR] / "s01-e01.mp4").write_bytes(b"raw")
        (tmp_path / "s01-e01.mp3").write_bytes(b"seg")
        episodes = [{"id": "e01", "file": "s01-e01.mp3"}]
        entry = EpisodeEntry(id="e01", file="s01-e01.mp4")

        def fake_mux(_src, _seg, out):
            out.write_bytes(b"muxed")
            return out

        monkeypatch.setattr(video_module.ffmpeg_tools, "mux_audio", fake_mux)
        monkeypatch.setattr(
            video_module.ffmpeg_tools,
            "compress",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not compress")),
        )
        finalize_module.finalize_episode(self.Cfg(), dirs, entry, "e01", episodes, True)
        assert entry.compress == "skipped"
        assert (tmp_path / "s01-e01.mp4").is_file()


class TestWatermarkPass:
    """finalize()'s 7a pre-burn: compress re-arms only on an actual change,
    and one failing episode never aborts the season."""

    class Cfg:
        season = "s01"
        watermark_enabled = True

    def _setup(self, tmp_path, episodes: list[str]) -> dict[str, Any]:
        cfg_mod = finalize_module.config
        (tmp_path / "config.json").write_text(json.dumps({"version": cfg_mod.CONFIG_VERSION}), encoding="utf-8")
        season_dir = tmp_path / "acct" / "s01"
        season_dir.mkdir(parents=True)
        (season_dir / "config.json").write_text(json.dumps({"version": cfg_mod.CONFIG_VERSION}), encoding="utf-8")
        dirs = cfg_mod.season_dirs(tmp_path, "acct", "s01")
        dirs["analysis"].mkdir(parents=True)
        (dirs["analysis"] / "episodes.json").write_text(json.dumps({"episodes": [{"id": ep} for ep in episodes]}), encoding="utf-8")
        dirs["video"].mkdir(parents=True)
        dirs["raw"].mkdir(parents=True)
        manifest = video_module.Manifest()
        for episode in episodes:
            entry = manifest.entry(episode)
            entry.status = "completed"
            entry.file = f"s01-{episode}.mp4"
            entry.compress = "done"
            (dirs[video_module.RAW_DIR] / entry.file).write_bytes(b"render")
            (dirs["video"] / entry.file).write_bytes(b"final")
        video_module.save_manifest(dirs, manifest)
        return dirs

    def _arm(self, tmp_path, monkeypatch, watermarked: dict[str, bool], burn) -> None:
        monkeypatch.setattr(finalize_module, "load_season_config", lambda root, account, season: self.Cfg())
        monkeypatch.setattr(finalize_module, "finalize_episode", lambda *a, **k: None)
        wm_tools = finalize_module.watermark_tools
        monkeypatch.setattr(wm_tools, "watermark_options", lambda cfg: {"position": "bottom/right", "scale": 0.1})
        monkeypatch.setattr(wm_tools, "episode_watermarked", lambda dirs, options, file: watermarked[file])
        monkeypatch.setattr(wm_tools, "watermark_episode", lambda cfg, dirs, episode, force: burn(episode))
        # the mux/compress plan below: every entry is already up to date
        monkeypatch.setattr(video_module, "is_final", lambda _p: True)
        monkeypatch.setattr(video_module, "maybe_concat_full", lambda *a, **k: None)
        prog = finalize_module.progress
        monkeypatch.setattr(prog, "begin", lambda *a, **k: None)
        monkeypatch.setattr(prog, "current", lambda: None)
        monkeypatch.setattr(prog, "report", lambda *a, **k: None)

    def _finalize(self, tmp_path, force: bool = False) -> int:
        monkey = finalize_module
        return monkey.finalize(tmp_path, "acct", "s01", force, "", False)

    def test_already_watermarked_keeps_compress_done(self, tmp_path, monkeypatch) -> None:
        self._setup(tmp_path, ["e01"])
        self._arm(tmp_path, monkeypatch, {"s01-e01.mp4": True}, lambda episode: True)
        assert self._finalize(tmp_path) == 0
        dirs = finalize_module.config.season_dirs(tmp_path, "acct", "s01")
        entry = video_module.load_manifest(dirs).entries["e01"]
        assert entry.compress == "done"  # the burn changed nothing that matters

    def test_reburn_under_sidecar_mismatch_re_arms_compress(self, tmp_path, monkeypatch) -> None:
        self._setup(tmp_path, ["e01"])
        self._arm(tmp_path, monkeypatch, {"s01-e01.mp4": False}, lambda episode: True)
        # returns 1 because the re-armed entry is still pending (the no-op
        # finalize_episode above leaves it that way)
        assert self._finalize(tmp_path) == 1
        dirs = finalize_module.config.season_dirs(tmp_path, "acct", "s01")
        entry = video_module.load_manifest(dirs).entries["e01"]
        assert entry.compress == "pending"  # a real change must re-run 7b/7c
        assert entry.compress_error == ""

    def test_force_run_does_not_re_arm(self, tmp_path, monkeypatch) -> None:
        self._setup(tmp_path, ["e01"])
        self._arm(tmp_path, monkeypatch, {"s01-e01.mp4": False}, lambda episode: True)
        assert self._finalize(tmp_path, force=True) == 0
        dirs = finalize_module.config.season_dirs(tmp_path, "acct", "s01")
        entry = video_module.load_manifest(dirs).entries["e01"]
        assert entry.compress == "done"  # --force redoes everything anyway

    def test_failing_episode_does_not_abort_the_season(self, tmp_path, monkeypatch) -> None:
        self._setup(tmp_path, ["e01", "e02"])
        watermarked = {"s01-e01.mp4": True, "s01-e02.mp4": True}

        def burn(episode: str) -> bool:
            if episode == "e01":
                msg = "disk full"
                raise OSError(msg)
            return False

        self._arm(tmp_path, monkeypatch, watermarked, burn)
        # nothing was generated (one burn failed, one was already marked,
        # every entry up to date): EXIT_REUSED
        assert self._finalize(tmp_path) == finalize_module.config.EXIT_REUSED
        dirs = finalize_module.config.season_dirs(tmp_path, "acct", "s01")
        entries = video_module.load_manifest(dirs).entries
        assert entries["e01"].compress == "done"  # untouched by the failure
        assert entries["e02"].compress == "done"
