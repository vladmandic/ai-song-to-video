"""Unit tests for the finalize workflow (app/finalize.py): the 7b/7c/7d
post-processing split out of the video workflow."""

# signature-mirroring fakes and fixture params intentionally ignore their names
# pylint: disable=unused-argument

from __future__ import annotations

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
